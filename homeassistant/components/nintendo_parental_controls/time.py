"""Time platform for Nintendo parental controls."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import time
from enum import StrEnum
import logging
from typing import Any, override

from pynintendoparental.device import Device
from pynintendoparental.exceptions import BedtimeOutOfRangeError

from homeassistant.components.time import TimeEntity, TimeEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    BEDTIME_ALARM_DISABLE,
    BEDTIME_ALARM_MAX,
    BEDTIME_ALARM_MIN,
    BEDTIME_END_TIME_MAX,
    BEDTIME_END_TIME_MIN,
    DOMAIN,
)
from .coordinator import NintendoParentalControlsConfigEntry, NintendoUpdateCoordinator
from .entity import NintendoDevice

_LOGGER = logging.getLogger(__name__)

# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 1


class NintendoParentalControlsTime(StrEnum):
    """Store keys for Nintendo Parental time."""

    BEDTIME_ALARM = "bedtime_alarm"
    BEDTIME_END_TIME = "bedtime_end_time"


@dataclass(kw_only=True, frozen=True)
class NintendoParentalControlsTimeEntityDescription(TimeEntityDescription):
    """Description for Nintendo Parental time entities."""

    value_fn: Callable[[Device], time | None]
    set_value_fn: Callable[[Device, time], Coroutine[Any, Any, None]]


TIME_DESCRIPTIONS: tuple[NintendoParentalControlsTimeEntityDescription, ...] = (
    NintendoParentalControlsTimeEntityDescription(
        key=NintendoParentalControlsTime.BEDTIME_ALARM,
        translation_key=NintendoParentalControlsTime.BEDTIME_ALARM,
        value_fn=lambda device: device.bedtime_alarm,
        set_value_fn=lambda device, value: device.set_bedtime_alarm(value=value),
    ),
    NintendoParentalControlsTimeEntityDescription(
        key=NintendoParentalControlsTime.BEDTIME_END_TIME,
        translation_key=NintendoParentalControlsTime.BEDTIME_END_TIME,
        value_fn=lambda device: device.bedtime_end,
        set_value_fn=lambda device, value: device.set_bedtime_end_time(value=value),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NintendoParentalControlsConfigEntry,
    async_add_devices: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the time platform."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _check_devices() -> None:
        new_devices = [
            device
            for device in coordinator.api.devices.values()
            if device.device_id not in known_devices
        ]
        if not new_devices:
            return
        known_devices.update(device.device_id for device in new_devices)
        async_add_devices(
            NintendoParentalControlsTimeEntity(coordinator, device, entity)
            for device in new_devices
            for entity in TIME_DESCRIPTIONS
        )

    _check_devices()
    entry.async_on_unload(coordinator.async_add_listener(_check_devices))


class NintendoParentalControlsTimeEntity(NintendoDevice, TimeEntity):
    """Represent a single time entity."""

    entity_description: NintendoParentalControlsTimeEntityDescription

    def __init__(
        self,
        coordinator: NintendoUpdateCoordinator,
        device: Device,
        description: NintendoParentalControlsTimeEntityDescription,
    ) -> None:
        """Initialize the time entity."""
        super().__init__(coordinator=coordinator, device=device, key=description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> time | None:
        """Return the time."""
        return self.entity_description.value_fn(self._device)

    @override
    async def async_set_value(self, value: time) -> None:
        """Update the value."""
        try:
            await self.entity_description.set_value_fn(self._device, value)
        except BedtimeOutOfRangeError as exc:
            if (
                self.entity_description.key
                == NintendoParentalControlsTime.BEDTIME_END_TIME
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="bedtime_end_time_out_of_range",
                    translation_placeholders={
                        "value": value.strftime("%H:%M"),
                        "bedtime_end_time_max": BEDTIME_END_TIME_MAX,
                        "bedtime_end_time_min": BEDTIME_END_TIME_MIN,
                        "bedtime_alarm_disable": BEDTIME_ALARM_DISABLE,
                    },
                ) from exc
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="bedtime_alarm_out_of_range",
                translation_placeholders={
                    "value": value.strftime("%H:%M"),
                    "bedtime_alarm_max": BEDTIME_ALARM_MAX,
                    "bedtime_alarm_min": BEDTIME_ALARM_MIN,
                    "bedtime_alarm_disable": BEDTIME_ALARM_DISABLE,
                },
            ) from exc
