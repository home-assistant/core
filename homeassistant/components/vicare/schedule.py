"""Schedule helpers for the ViCare integration."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import time
from itertools import pairwise
from typing import Any

from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareNotSupportedFeatureError,
)

from homeassistant.const import ATTR_MODE
from homeassistant.core import ServiceResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN, VICARE_API_ERRORS
from .services import ATTR_FROM, ATTR_TO, WEEKDAYS


@dataclass(frozen=True)
class ScheduleConstraints:
    """Limits a device sets for the slots of a schedule."""

    modes: list[str]
    max_entries: int
    overlap_allowed: bool
    resolution: int


def _minutes(value: time) -> int:
    """Return the minutes since midnight, counting the end of the day as 1440."""
    if value == time.max:
        return 24 * 60
    return value.hour * 60 + value.minute


def validate_slots(
    slots_by_day: Mapping[str, list[dict[str, Any]]],
    constraints: ScheduleConstraints,
    ha_to_vicare_mode: Mapping[str, str],
) -> None:
    """Raise if slots do not fit the constraints of the device."""
    vicare_to_ha_mode = {value: key for key, value in ha_to_vicare_mode.items()}
    for day, slots in slots_by_day.items():
        if len(slots) > constraints.max_entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="schedule_too_many_slots",
                translation_placeholders={
                    "day": day,
                    "max_entries": str(constraints.max_entries),
                },
            )
        for slot in slots:
            if ha_to_vicare_mode[slot[ATTR_MODE]] not in constraints.modes:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="schedule_mode_not_supported",
                    translation_placeholders={
                        "mode": slot[ATTR_MODE],
                        "modes": ", ".join(
                            vicare_to_ha_mode.get(mode, mode)
                            for mode in constraints.modes
                        ),
                    },
                )
            for value in (slot[ATTR_FROM], slot[ATTR_TO]):
                if _minutes(value) % constraints.resolution:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="schedule_time_off_grid",
                        translation_placeholders={
                            "time": value.strftime("%H:%M"),
                            "resolution": str(constraints.resolution),
                        },
                    )
        if constraints.overlap_allowed:
            continue
        ordered = sorted(slots, key=lambda slot: slot[ATTR_FROM])
        for previous, current in pairwise(ordered):
            if current[ATTR_FROM] < previous[ATTR_TO]:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="schedule_slots_overlap",
                    translation_placeholders={"day": day},
                )


def _to_vicare_time(value: time) -> str:
    """Format a slot time for ViCare, which marks the end of the day as 24:00."""
    if value == time.max:
        return "24:00"
    return value.strftime("%H:%M")


def to_ha_schedule(
    schedule: Mapping[str, Any], vicare_to_ha_mode: Mapping[str, str]
) -> ServiceResponse:
    """Convert a ViCare schedule to the format of the schedule actions."""
    return {
        day: [
            {
                ATTR_FROM: f"{slot['start']}:00",
                ATTR_TO: f"{slot['end']}:00",
                ATTR_MODE: vicare_to_ha_mode.get(slot["mode"], slot["mode"]),
            }
            for slot in sorted(schedule[day[:3]], key=lambda entry: entry["position"])
        ]
        for day in WEEKDAYS
    }


def to_vicare_schedule(
    current: Mapping[str, Any],
    slots_by_day: Mapping[str, list[dict[str, Any]]],
    ha_to_vicare_mode: Mapping[str, str],
) -> dict[str, Any]:
    """Convert slots to a ViCare schedule, keeping the current slots of other days."""
    schedule = {day[:3]: current[day[:3]] for day in WEEKDAYS}
    for day, slots in slots_by_day.items():
        schedule[day[:3]] = [
            {
                "start": _to_vicare_time(slot[ATTR_FROM]),
                "end": _to_vicare_time(slot[ATTR_TO]),
                "mode": ha_to_vicare_mode[slot[ATTR_MODE]],
                "position": position,
            }
            for position, slot in enumerate(slots)
        ]
    return schedule


def read_schedule_data[T](read: Callable[[], T], not_supported_key: str) -> T:
    """Read schedule data, translating unsupported features and API errors."""
    try:
        return read()
    except PyViCareNotSupportedFeatureError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=not_supported_key,
        ) from err
    except VICARE_API_ERRORS as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="api_error",
        ) from err


def write_schedule(write: Callable[[], Any], not_set_key: str) -> None:
    """Write a schedule, translating rejected commands and API errors."""
    try:
        write()
    except PyViCareCommandError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=not_set_key,
            translation_placeholders={"error": err.message},
        ) from err
    except VICARE_API_ERRORS as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="api_error",
        ) from err
