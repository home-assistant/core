"""Support for Honeywell Lyric time platform."""

from datetime import time
import logging
from typing import override

from aiolyric.objects.device import LyricDevice
from aiolyric.objects.location import LyricLocation

from homeassistant.components.time import TimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LYRIC_EXCEPTIONS, PRESET_HOLD_UNTIL
from .coordinator import LyricConfigEntry, LyricDataUpdateCoordinator
from .entity import LyricDeviceEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

# The step Resideo documents, for thermostats that don't report their own
DEFAULT_TIME_INCREMENT = 15


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LyricConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Honeywell Lyric time entities based on a config entry."""
    coordinator = entry.runtime_data

    async_add_entities(
        LyricHoldUntilTime(coordinator, location, device)
        for location in coordinator.data.locations
        for device in location.devices
        # Only LCC thermostats support holds
        if device.changeable_values.thermostat_setpoint_status
    )


class LyricHoldUntilTime(LyricDeviceEntity, TimeEntity):
    """Time entity for when a Honeywell Lyric thermostat hold ends."""

    _attr_translation_key = "hold_until"

    def __init__(
        self,
        coordinator: LyricDataUpdateCoordinator,
        location: LyricLocation,
        device: LyricDevice,
    ) -> None:
        """Initialize the hold until time entity."""
        super().__init__(
            coordinator,
            location,
            device,
            f"{device.mac_id}_hold_until",
        )

    @property
    @override
    def native_value(self) -> time | None:
        """Return the time the hold ends, or None when not holding until a time."""
        values = self.device.changeable_values
        if values.thermostat_setpoint_status != PRESET_HOLD_UNTIL:
            return None
        # Right after a hold is set, nextPeriodTime is still the next schedule
        # change. holdUntil is already right, but isn't a time on every device.
        return dt_util.parse_time(values.hold_until or "") or dt_util.parse_time(
            values.next_period_time or ""
        )

    @override
    async def async_set_value(self, value: time) -> None:
        """Hold the current setpoints until the given time."""
        step = self.device.allowed_time_increments or DEFAULT_TIME_INCREMENT
        if value.minute % step or value.second:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="hold_until_invalid_time",
                translation_placeholders={"step": str(step)},
            )

        next_period_time = value.strftime("%H:%M:%S")
        _LOGGER.debug("Hold until passed to lyric: %s", next_period_time)
        try:
            await self._update_thermostat(
                self.location,
                self.device,
                thermostat_setpoint_status=PRESET_HOLD_UNTIL,
                next_period_time=next_period_time,
            )
        except LYRIC_EXCEPTIONS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_to_set_hold_time",
            ) from err
        finally:
            await self.coordinator.async_refresh()
