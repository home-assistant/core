"""Number platform for Nintendo Parental controls."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, override

from pynintendoparental.device import Device

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NintendoParentalControlsConfigEntry, NintendoUpdateCoordinator
from .entity import NintendoDevice

PARALLEL_UPDATES = 1


class NintendoParentalNumber(StrEnum):
    """Store keys for Nintendo Parental numbers."""

    TODAY_MAX_SCREENTIME = "today_max_screentime"


@dataclass(kw_only=True, frozen=True)
class NintendoParentalControlsNumberEntityDescription(NumberEntityDescription):
    """Description for Nintendo Parental number entities."""

    value_fn: Callable[[Device], int | float | None]
    set_native_value_fn: Callable[[Device, float], Coroutine[Any, Any, None]]


NUMBER_DESCRIPTIONS: tuple[NintendoParentalControlsNumberEntityDescription, ...] = (
    NintendoParentalControlsNumberEntityDescription(
        key=NintendoParentalNumber.TODAY_MAX_SCREENTIME,
        translation_key=NintendoParentalNumber.TODAY_MAX_SCREENTIME,
        native_min_value=-1,
        native_step=1,
        native_max_value=360,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        mode=NumberMode.BOX,
        set_native_value_fn=lambda device, value: device.update_max_daily_playtime(
            minutes=value
        ),
        value_fn=lambda device: device.limit_time,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NintendoParentalControlsConfigEntry,
    async_add_devices: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up number platform."""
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
            NintendoParentalControlsNumberEntity(coordinator, device, entity)
            for device in new_devices
            for entity in NUMBER_DESCRIPTIONS
        )

    _check_devices()
    entry.async_on_unload(coordinator.async_add_listener(_check_devices))


class NintendoParentalControlsNumberEntity(NintendoDevice, NumberEntity):
    """Represent a Nintendo Parental number entity."""

    entity_description: NintendoParentalControlsNumberEntityDescription

    def __init__(
        self,
        coordinator: NintendoUpdateCoordinator,
        device: Device,
        description: NintendoParentalControlsNumberEntityDescription,
    ) -> None:
        """Initialize the time entity."""
        super().__init__(coordinator=coordinator, device=device, key=description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state of the entity."""
        return self.entity_description.value_fn(self._device)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update entity state."""
        await self.entity_description.set_native_value_fn(self._device, value)
