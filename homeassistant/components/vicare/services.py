"""Services for the Viessmann ViCare integration."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import time
from enum import StrEnum
from itertools import pairwise
from typing import Any

import probatio
from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareNotSupportedFeatureError,
)

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.water_heater import DOMAIN as WATER_HEATER_DOMAIN
from homeassistant.const import ATTR_MODE
from homeassistant.core import (
    HomeAssistant,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN, HOLIDAY_PROGRAM_AT_HOME, HOLIDAY_PROGRAM_HOLIDAY
from .utils import VICARE_API_ERRORS


class ViCareService(StrEnum):
    """Store keys for ViCare services."""

    CANCEL_HOLIDAY = "cancel_holiday"
    GET_CIRCULATION_SCHEDULE = "get_circulation_schedule"
    GET_HOT_WATER_SCHEDULE = "get_hot_water_schedule"
    SCHEDULE_HOLIDAY = "schedule_holiday"
    SET_CIRCULATION_SCHEDULE = "set_circulation_schedule"
    SET_HOT_WATER_SCHEDULE = "set_hot_water_schedule"
    SET_VICARE_MODE = "set_vicare_mode"


class ViCareServiceArgument(StrEnum):
    """Store keys for ViCare service arguments."""

    END_DATE = "end_date"
    PROGRAM = "program"
    START_DATE = "start_date"
    VICARE_MODE = "vicare_mode"


HOLIDAY_PROGRAM_SCHEMA = probatio.In([HOLIDAY_PROGRAM_HOLIDAY, HOLIDAY_PROGRAM_AT_HOME])

WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

ATTR_FROM = "from"
ATTR_TO = "to"

HA_TO_VICARE_CIRCULATION_MODE = {
    "on": "on",
    "cycles_5_25": "5/25-cycles",
    "cycles_5_10": "5/10-cycles",
}

# Every mode in the PyViCare device dumps. top, normal and temp-2 are the time
# phase statuses of the Vitotronic 200 WO1C heat pump control unit.
HA_TO_VICARE_HOT_WATER_MODE = {
    "on": "on",
    "normal": "normal",
    "top": "top",
    "temp_2": "temp-2",
}


def _whole_minute_time(value: Any) -> time:
    """Parse a slot time in whole minutes, 24:00 is the end of the day."""
    if value in ("24:00", "24:00:00"):
        return time.max
    parsed = cv.time(value)
    if parsed.second or parsed.microsecond:
        raise probatio.Invalid(f"Time must be in whole minutes: {value}")
    return parsed


def _slot_time(value: Any) -> time:
    """Parse a slot time on a 10-minute grid, 24:00 is the end of the day."""
    parsed = _whole_minute_time(value)
    if parsed.minute % 10 and parsed != time.max:
        raise probatio.Invalid(f"Time must be on a 10-minute grid: {value}")
    return parsed


def _validate_slot(slot: dict[str, Any]) -> dict[str, Any]:
    """Validate that a slot ends after it starts, 00:00 as end is the end of day."""
    if slot[ATTR_TO] == time.min:
        slot[ATTR_TO] = time.max
    if slot[ATTR_TO] <= slot[ATTR_FROM]:
        raise probatio.Invalid(
            f"End time {slot[ATTR_TO]} must be after start time {slot[ATTR_FROM]}"
        )
    return slot


def _schedule_schema(
    slot_time: Callable[[Any], time], modes: Iterable[str]
) -> dict[str | probatio.Marker, Any]:
    """Return the weekday fields of a set schedule action."""
    slot_schema = probatio.All(
        probatio.Schema(
            {
                probatio.Required(ATTR_FROM): slot_time,
                probatio.Required(ATTR_TO): slot_time,
                probatio.Required(ATTR_MODE): probatio.In(list(modes)),
            }
        ),
        _validate_slot,
    )
    return {
        probatio.Optional(day): probatio.All(probatio.EnsureList(), [slot_schema])
        for day in WEEKDAYS
    }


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


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the services for the Viessmann ViCare integration."""

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.SET_VICARE_MODE,
        entity_domain=CLIMATE_DOMAIN,
        schema={probatio.Required(ViCareServiceArgument.VICARE_MODE): cv.string},
        func="set_vicare_mode",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.SCHEDULE_HOLIDAY,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            probatio.Optional(
                ViCareServiceArgument.PROGRAM, default=HOLIDAY_PROGRAM_HOLIDAY
            ): HOLIDAY_PROGRAM_SCHEMA,
            probatio.Required(ViCareServiceArgument.START_DATE): cv.date,
            probatio.Required(ViCareServiceArgument.END_DATE): cv.date,
        },
        func="schedule_holiday",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.CANCEL_HOLIDAY,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            probatio.Optional(
                ViCareServiceArgument.PROGRAM, default=HOLIDAY_PROGRAM_HOLIDAY
            ): HOLIDAY_PROGRAM_SCHEMA,
        },
        func="cancel_holiday",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.GET_CIRCULATION_SCHEDULE,
        entity_domain=WATER_HEATER_DOMAIN,
        schema=None,
        func="get_circulation_schedule",
        supports_response=SupportsResponse.ONLY,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.SET_CIRCULATION_SCHEDULE,
        entity_domain=WATER_HEATER_DOMAIN,
        schema=_schedule_schema(_slot_time, HA_TO_VICARE_CIRCULATION_MODE),
        func="set_circulation_schedule",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.GET_HOT_WATER_SCHEDULE,
        entity_domain=WATER_HEATER_DOMAIN,
        schema=None,
        func="get_hot_water_schedule",
        supports_response=SupportsResponse.ONLY,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ViCareService.SET_HOT_WATER_SCHEDULE,
        entity_domain=WATER_HEATER_DOMAIN,
        schema=_schedule_schema(_whole_minute_time, HA_TO_VICARE_HOT_WATER_MODE),
        func="set_hot_water_schedule",
    )
