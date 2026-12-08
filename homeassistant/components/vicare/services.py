"""Services for the Viessmann ViCare integration."""

from collections.abc import Callable, Iterable
from datetime import time
from enum import StrEnum
from typing import Any

import probatio

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.water_heater import DOMAIN as WATER_HEATER_DOMAIN
from homeassistant.const import ATTR_MODE
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN


class ViCareService(StrEnum):
    """Store keys for ViCare services."""

    GET_CIRCULATION_SCHEDULE = "get_circulation_schedule"
    GET_HOT_WATER_SCHEDULE = "get_hot_water_schedule"
    SET_CIRCULATION_SCHEDULE = "set_circulation_schedule"
    SET_HOT_WATER_SCHEDULE = "set_hot_water_schedule"
    SET_VICARE_MODE = "set_vicare_mode"


class ViCareServiceArgument(StrEnum):
    """Store keys for ViCare service arguments."""

    VICARE_MODE = "vicare_mode"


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
