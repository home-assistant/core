"""Roth Touchline SL controller operating mode select."""

from collections.abc import Callable
from typing import override

from aiohttp import ClientError
from pytouchlinesl import OperatingMode
from pytouchlinesl.client import RothAPIError

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TouchlineSLConfigEntry, TouchlineSLModuleCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TouchlineSLConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one select per controller with writable modes."""

    def async_discover(coordinator: TouchlineSLModuleCoordinator) -> None:
        """Add the select now or when a later update finds writable modes."""
        if coordinator.data.writable_operating_modes:
            async_add_entities([TouchlineSLOperatingMode(coordinator)])
            return

        unsubscribe: Callable[[], None] | None = None

        @callback
        def async_stop_discovery() -> None:
            nonlocal unsubscribe
            if unsubscribe is not None:
                unsubscribe()
                unsubscribe = None

        @callback
        def async_check_writable_modes() -> None:
            if entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
                return
            if coordinator.data.writable_operating_modes:
                async_stop_discovery()
                async_add_entities([TouchlineSLOperatingMode(coordinator)])

        unsubscribe = coordinator.async_add_listener(async_check_writable_modes)
        entry.async_on_unload(async_stop_discovery)

    for coordinator in entry.runtime_data:
        async_discover(coordinator)


class TouchlineSLOperatingMode(
    CoordinatorEntity[TouchlineSLModuleCoordinator], SelectEntity
):
    """Select the operating mode of a Touchline SL controller."""

    _attr_has_entity_name = True
    _attr_translation_key = "operating_mode"

    def __init__(self, coordinator: TouchlineSLModuleCoordinator) -> None:
        """Initialize the controller select."""
        super().__init__(coordinator)
        module_id = coordinator.module.id
        self._attr_unique_id = f"{module_id}-operating-mode"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, module_id)})

    @property
    @override
    def available(self) -> bool:
        """Return whether the module still has writable options."""
        return super().available and bool(
            self.coordinator.data.writable_operating_modes
        )

    @property
    @override
    def options(self) -> list[str]:
        """Return the writable options reported by the installer menu."""
        return [
            mode.name.lower() for mode in self.coordinator.data.writable_operating_modes
        ]

    @property
    @override
    def current_option(self) -> str | None:
        """Return the mode last reported by the controller."""
        mode = self.coordinator.data.operating_mode
        return mode.name.lower() if mode is not None else None

    @override
    async def async_select_option(self, option: str) -> None:
        """Select a controller-wide operating mode and refresh its state."""
        try:
            await self.coordinator.module.set_operating_mode(
                OperatingMode[option.upper()]
            )
        except (RothAPIError, NotImplementedError, ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_operating_mode_failed",
            ) from err
        await self.coordinator.async_request_refresh()
