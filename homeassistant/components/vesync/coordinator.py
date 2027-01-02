"""Class to manage VeSync data updates."""

import asyncio
from datetime import timedelta
import logging
import time
from typing import TYPE_CHECKING, Any, override

from pyvesync import VeSync
from pyvesync.base_devices import VeSyncBaseDevice
from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.const import AirFryerPresetRecipe
from pyvesync.utils.errors import VeSyncError, VeSyncLoginError

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .common import device_id
from .const import (
    DOMAIN,
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_ENERGY,
    UPDATE_INTERVAL_FIRMWARE,
    VS_DISCOVERY,
)

_LOGGER = logging.getLogger(__name__)

type VesyncConfigEntry = ConfigEntry[VeSyncDataCoordinator]


def _is_active(
    config_entry: VesyncConfigEntry, coordinator: VeSyncDataCoordinator
) -> bool:
    """Return if the entry is loaded and still uses the coordinator."""
    return (
        config_entry.state is ConfigEntryState.LOADED
        and config_entry.runtime_data is coordinator
    )


@callback
def async_reload_if_list_emptied(
    hass: HomeAssistant,
    coordinator: VeSyncDataCoordinator,
    known_devices: list[VeSyncBaseDevice],
) -> bool:
    """Reload the entry if the device list came back empty, return if it did.

    pyvesync drops all device objects on an empty list, while the entities still
    use them. A reload sets them up again once the devices are back.
    """
    if not known_devices or coordinator.manager.devices:
        return False
    if _is_active(coordinator.config_entry, coordinator):
        _LOGGER.info("The VeSync device list came back empty, reloading the entry")
        hass.config_entries.async_schedule_reload(coordinator.config_entry.entry_id)
    return True


async def async_add_new_devices(
    hass: HomeAssistant, config_entry: VesyncConfigEntry, *, remove_stale: bool = False
) -> None:
    """Fetch the device list, add new devices and optionally remove gone ones."""
    coordinator = config_entry.runtime_data
    manager = coordinator.manager
    # One check at a time, so the action and the timer never add a device twice
    async with coordinator.device_list_lock:
        known_devices = list(manager.devices)
        new_devices: list[VeSyncBaseDevice[Any]] = []
        try:
            await manager.get_devices()
            if not _is_active(config_entry, coordinator):
                # The entry was unloaded or reloaded during the request
                return
            if async_reload_if_list_emptied(hass, coordinator, known_devices):
                return
            if not known_devices and manager.devices:
                _LOGGER.info("The VeSync device list is no longer empty")
            if remove_stale:
                # The list is current now, whatever happens to new devices below
                async_remove_stale_devices(hass, config_entry)
            new_devices = [
                device for device in manager.devices if device not in known_devices
            ]
            update_error: VeSyncError | None = None
            for device in new_devices:
                try:
                    await device.update()
                except VeSyncLoginError as err:
                    # Rejected credentials matter more than any other error
                    if not isinstance(update_error, VeSyncLoginError):
                        update_error = err
                except VeSyncError as err:
                    if update_error is None:
                        update_error = err
            if update_error is not None:
                raise update_error
        finally:
            # Devices get_devices added count as known on the next call. The
            # platforms are gone once the entry started to unload.
            if new_devices and _is_active(config_entry, coordinator):
                async_dispatcher_send(
                    hass, VS_DISCOVERY.format(config_entry.entry_id), new_devices
                )


@callback
def async_remove_stale_devices(
    hass: HomeAssistant, config_entry: VesyncConfigEntry
) -> None:
    """Remove devices that are no longer in the VeSync account."""
    manager = config_entry.runtime_data.manager
    if not manager.devices:
        # An empty list is more likely a cloud hiccup than an empty account
        return
    known_ids = {device_id(device) for device in manager.devices}
    device_registry = dr.async_get(hass)
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    ):
        if not any(
            domain == DOMAIN and identifier in known_ids
            for domain, identifier in device_entry.identifiers
        ):
            device_registry.async_remove_device(device_entry.id)


class VeSyncDataCoordinator(DataUpdateCoordinator[None]):
    """Class representing data coordinator for VeSync devices."""

    config_entry: VesyncConfigEntry
    update_time: float | None = None

    def __init__(
        self, hass: HomeAssistant, config_entry: VesyncConfigEntry, manager: VeSync
    ) -> None:
        """Initialize."""
        self.manager = manager
        # Firmware is checked during config entry setup
        self.firmware_update_time = time.time()
        self._fryer_recipes: dict[tuple[str, int], AirFryerPresetRecipe] = {}
        self.device_list_lock = asyncio.Lock()
        # Held while devices are polled, or while a cook is checked and sent
        self.update_lock = asyncio.Lock()
        # The fryer being checked; its entities keep their state until that is done
        self.checked_fryer: VeSyncFryer | None = None

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="VeSyncDataCoordinator",
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )

    def should_update_energy(self) -> bool:
        """Test if specified update interval has been exceeded."""
        if self.update_time is None:
            return True

        return time.time() - self.update_time >= UPDATE_INTERVAL_ENERGY

    def should_check_firmware(self) -> bool:
        """Test if the firmware check interval has been exceeded."""
        return time.time() - self.firmware_update_time >= UPDATE_INTERVAL_FIRMWARE

    def fryer_recipe(self, device: VeSyncFryer, chamber: int) -> AirFryerPresetRecipe:
        """Return the recipe selected for a fryer basket."""
        key = (device.cid, chamber)
        recipe = self._fryer_recipes.get(key)
        # Start over with the mode's defaults if the fryer changed its unit
        if recipe is None or recipe.temp_unit != device.temp_unit.code:
            recipe = device.get_mode_recipe(recipe.cook_mode if recipe else None)
            if TYPE_CHECKING:
                assert recipe is not None
            self._fryer_recipes[key] = recipe
        return recipe

    def set_fryer_recipe(
        self, device: VeSyncFryer, chamber: int, recipe: AirFryerPresetRecipe
    ) -> None:
        """Store the recipe for a fryer basket and update its entities."""
        self._fryer_recipes[(device.cid, chamber)] = recipe
        self.async_update_device_listeners(device)

    @callback
    def async_update_device_listeners(self, device: VeSyncBaseDevice[Any]) -> None:
        """Update the entities of one device, without touching the others."""
        if device is self.checked_fryer:
            return
        for update_callback, context in list(self._listeners.values()):
            if context == device_id(device):
                update_callback()

    @override
    async def _async_update_data(self) -> None:
        """Fetch data from API endpoint."""
        try:
            async with self.update_lock:
                await self.manager.update_all_devices()

                if self.should_update_energy():
                    self.update_time = time.time()
                    for outlet in self.manager.devices.outlets:
                        await outlet.update_energy()

                if self.should_check_firmware():
                    await self.manager.check_firmware()
                    self.firmware_update_time = time.time()
        except VeSyncLoginError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except VeSyncError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="update_failed"
            ) from err
