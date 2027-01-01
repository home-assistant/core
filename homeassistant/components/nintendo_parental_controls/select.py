"""Nintendo Switch Parental Controls select entity definitions."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, override

from pynintendoparental.device import Device
from pynintendoparental.enum import DeviceTimerMode

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NintendoParentalControlsConfigEntry, NintendoUpdateCoordinator
from .entity import NintendoDevice

PARALLEL_UPDATES = 1


class NintendoParentalSelect(StrEnum):
    """Store keys for Nintendo Parental Controls select entities."""

    TIMER_MODE = "timer_mode"


@dataclass(kw_only=True, frozen=True)
class NintendoParentalControlsSelectEntityDescription(SelectEntityDescription):
    """Description for Nintendo Parental Controls select entities."""

    get_option: Callable[[Device], DeviceTimerMode | None]
    set_option_fn: Callable[[Device, DeviceTimerMode], Coroutine[Any, Any, None]]
    options_enum: type[DeviceTimerMode]


SELECT_DESCRIPTIONS: tuple[NintendoParentalControlsSelectEntityDescription, ...] = (
    NintendoParentalControlsSelectEntityDescription(
        key=NintendoParentalSelect.TIMER_MODE,
        translation_key=NintendoParentalSelect.TIMER_MODE,
        get_option=lambda device: device.timer_mode,
        set_option_fn=lambda device, option: device.set_timer_mode(option),
        options_enum=DeviceTimerMode,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NintendoParentalControlsConfigEntry,
    async_add_devices: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the select platform."""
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
            NintendoParentalSelectEntity(
                coordinator=coordinator,
                device=device,
                description=description,
            )
            for device in new_devices
            for description in SELECT_DESCRIPTIONS
        )

    _check_devices()
    entry.async_on_unload(coordinator.async_add_listener(_check_devices))


class NintendoParentalSelectEntity(NintendoDevice, SelectEntity):
    """Nintendo Parental Controls select entity."""

    entity_description: NintendoParentalControlsSelectEntityDescription

    def __init__(
        self,
        coordinator: NintendoUpdateCoordinator,
        device: Device,
        description: NintendoParentalControlsSelectEntityDescription,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator=coordinator, device=device, key=description.key)
        self.entity_description = description

    @property
    @override
    def current_option(self) -> str | None:
        """Return the current selected option."""
        option = self.entity_description.get_option(self._device)
        return option.name.lower() if option else None

    @property
    @override
    def options(self) -> list[str]:
        """Return a list of available options."""
        return [option.name.lower() for option in self.entity_description.options_enum]

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        enum_option = self.entity_description.options_enum[option.upper()]
        await self.entity_description.set_option_fn(self._device, enum_option)
        await self.coordinator.async_request_refresh()
