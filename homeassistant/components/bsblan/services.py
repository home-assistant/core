"""Support for BSB-LAN services."""

from datetime import time
from enum import StrEnum
import logging
from typing import TYPE_CHECKING, Any, Final

from bsblan import BSBLANError, DaySchedule, ScheduleUpdate, TimeSlot
import probatio

from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    service,
)

from .const import DOMAIN
from .helpers import async_sync_device_time

if TYPE_CHECKING:
    from . import BSBLanConfigEntry

LOGGER = logging.getLogger(__name__)


class BSBLanService(StrEnum):
    """Store keys for BSB-LAN services."""

    SYNC_TIME = "sync_time"
    SET_HOT_WATER_SCHEDULE = "set_hot_water_schedule"
    SET_HEATING_SCHEDULE = "set_heating_schedule"


class BSBLanServiceArgument(StrEnum):
    """Store keys for BSB-LAN service arguments."""

    MONDAY_SLOTS = "monday_slots"
    TUESDAY_SLOTS = "tuesday_slots"
    WEDNESDAY_SLOTS = "wednesday_slots"
    THURSDAY_SLOTS = "thursday_slots"
    FRIDAY_SLOTS = "friday_slots"
    SATURDAY_SLOTS = "saturday_slots"
    SUNDAY_SLOTS = "sunday_slots"


_DAY_NAME_SLOT_ATTR_PAIRS: tuple[tuple[str, str], ...] = (
    ("monday", BSBLanServiceArgument.MONDAY_SLOTS),
    ("tuesday", BSBLanServiceArgument.TUESDAY_SLOTS),
    ("wednesday", BSBLanServiceArgument.WEDNESDAY_SLOTS),
    ("thursday", BSBLanServiceArgument.THURSDAY_SLOTS),
    ("friday", BSBLanServiceArgument.FRIDAY_SLOTS),
    ("saturday", BSBLanServiceArgument.SATURDAY_SLOTS),
    ("sunday", BSBLanServiceArgument.SUNDAY_SLOTS),
)


# Schema for a single time slot
_SLOT_SCHEMA = probatio.Schema(
    {
        probatio.Required("start_time"): cv.time,
        probatio.Required("end_time"): cv.time,
    }
)


_MAX_TIME_SLOTS_PER_DAY = 3


_WEEKLY_SCHEDULE_FIELDS: Final[dict[probatio.Marker, Any]] = {
    probatio.Optional(slot_attr): probatio.All(
        probatio.EnsureList(),
        [_SLOT_SCHEMA],
        probatio.Length(max=_MAX_TIME_SLOTS_PER_DAY),
    )
    for _, slot_attr in _DAY_NAME_SLOT_ATTR_PAIRS
}


_WEEKLY_SCHEDULE_SCHEMA: dict[probatio.Marker, Any] = {
    probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
    **_WEEKLY_SCHEDULE_FIELDS,
}


SERVICE_SET_HOT_WATER_SCHEDULE_SCHEMA = probatio.All(
    _WEEKLY_SCHEDULE_SCHEMA,
    probatio.AtLeastOne(*(slot_attr for _, slot_attr in _DAY_NAME_SLOT_ATTR_PAIRS)),
)


SERVICE_SET_HEATING_SCHEDULE_SCHEMA = probatio.All(
    _WEEKLY_SCHEDULE_SCHEMA,
    probatio.AtLeastOne(*(slot_attr for _, slot_attr in _DAY_NAME_SLOT_ATTR_PAIRS)),
)


def _convert_time_slots_to_day_schedule(
    slots: list[dict[str, time]] | None,
) -> DaySchedule | None:
    """Convert list of time slot dicts to a DaySchedule object.

    Example: [{"start_time": time(6, 0), "end_time": time(8, 0)},
              {"start_time": time(17, 0), "end_time": time(21, 0)}]
    becomes: DaySchedule with two TimeSlot objects

    None returns None (don't modify this day).
    Empty list returns DaySchedule with empty slots (clear this day).
    """
    if slots is None:
        return None

    if not slots:
        return DaySchedule()

    time_slots = []
    for slot in slots:
        start_time = slot["start_time"]
        end_time = slot["end_time"]

        # Validate that end time is after start time
        if end_time <= start_time:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="end_time_before_start_time",
                translation_placeholders={
                    "start_time": start_time.strftime("%H:%M"),
                    "end_time": end_time.strftime("%H:%M"),
                },
            )

        time_slots.append(TimeSlot(start=start_time, end=end_time))
        LOGGER.debug(
            "Created time slot: %s-%s",
            start_time.strftime("%H:%M"),
            end_time.strftime("%H:%M"),
        )

    LOGGER.debug("Created DaySchedule with %d slots", len(time_slots))
    return DaySchedule(slots=tuple(time_slots))


def _build_weekly_schedule_days(
    service_call: ServiceCall,
) -> dict[str, DaySchedule | None]:
    """Build day-name -> schedule values from the service call data.

    Days omitted from the service call map to None, which tells python-bsblan not to
    modify that day.
    """
    try:
        return {
            day_name: _convert_time_slots_to_day_schedule(
                service_call.data.get(attr_name)
            )
            for day_name, attr_name in _DAY_NAME_SLOT_ATTR_PAIRS
        }
    except ValueError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_schedule",
        ) from err


def _resolve_config_entry(
    service_call: ServiceCall,
) -> tuple[BSBLanConfigEntry, dr.AnyDeviceEntry]:
    """Resolve device_id from a service call into a loaded BSBLAN config entry."""
    config_entry: BSBLanConfigEntry
    device, config_entry = service.async_get_device_and_config_entry(
        service_call.hass, DOMAIN, service_call.data[CommonServiceArgument.DEVICE_ID]
    )
    return config_entry, device


def _device_name(device_entry: dr.AnyDeviceEntry) -> str:
    """Return the best available display name for a device."""
    return device_entry.name_by_user or device_entry.name or device_entry.id


def _circuit_from_device(device_entry: dr.AnyDeviceEntry) -> int:
    """Extract the heating circuit number from a sub-device identifier."""
    for domain, identifier in device_entry.identifiers:
        if domain != DOMAIN:
            continue
        prefix, separator, suffix = identifier.rpartition("-circuit-")
        if separator and prefix and suffix.isdigit() and (circuit := int(suffix)) >= 1:
            return circuit
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_a_heating_circuit_device",
        translation_placeholders={"device_name": _device_name(device_entry)},
    )


def _ensure_water_heater_device(device_entry: dr.AnyDeviceEntry) -> None:
    """Validate the service targets the water heater sub-device."""
    for domain, identifier in device_entry.identifiers:
        if domain == DOMAIN and identifier.endswith("-water-heater"):
            return
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_a_water_heater_device",
        translation_placeholders={"device_name": _device_name(device_entry)},
    )


async def set_hot_water_schedule(service_call: ServiceCall) -> None:
    """Set hot water heating schedule."""
    entry, device_entry = _resolve_config_entry(service_call)
    _ensure_water_heater_device(device_entry)
    client = entry.runtime_data.client

    days = _build_weekly_schedule_days(service_call)
    dhw_schedule = ScheduleUpdate(**days)

    LOGGER.debug("Setting hot water schedule: %s", dhw_schedule)

    try:
        await client.set_hot_water_schedule(dhw_schedule)
    except BSBLANError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="set_schedule_failed",
            translation_placeholders={"error": str(err)},
        ) from err
    finally:
        await entry.runtime_data.slow_coordinator.async_refresh_schedule_after_write()


async def set_heating_schedule(service_call: ServiceCall) -> None:
    """Set heating circuit schedule."""
    entry, device_entry = _resolve_config_entry(service_call)
    client = entry.runtime_data.client

    circuit = _circuit_from_device(device_entry)
    if circuit not in entry.runtime_data.available_circuits:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_a_heating_circuit_device",
            translation_placeholders={"device_name": _device_name(device_entry)},
        )
    days = _build_weekly_schedule_days(service_call)
    heating_schedule = ScheduleUpdate(**days)

    LOGGER.debug(
        "Setting heating schedule for circuit %d: %s", circuit, heating_schedule
    )

    try:
        await client.set_heating_schedule(heating_schedule, circuit=circuit)
    except BSBLANError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="set_heating_schedule_failed",
            translation_placeholders={"error": str(err)},
        ) from err
    finally:
        await entry.runtime_data.slow_coordinator.async_refresh_heating_schedule_after_write(
            circuit
        )


async def async_sync_time(service_call: ServiceCall) -> None:
    """Synchronize BSB-LAN device time with Home Assistant."""
    entry, device_entry = _resolve_config_entry(service_call)
    client = entry.runtime_data.client
    await async_sync_device_time(
        client, device_entry.name or service_call.data[CommonServiceArgument.DEVICE_ID]
    )


SYNC_TIME_SCHEMA = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the BSB-LAN services."""
    hass.services.async_register(
        DOMAIN,
        BSBLanService.SET_HOT_WATER_SCHEDULE,
        set_hot_water_schedule,
        schema=SERVICE_SET_HOT_WATER_SCHEDULE_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        BSBLanService.SET_HEATING_SCHEDULE,
        set_heating_schedule,
        schema=SERVICE_SET_HEATING_SCHEDULE_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        BSBLanService.SYNC_TIME,
        async_sync_time,
        schema=SYNC_TIME_SCHEMA,
    )
