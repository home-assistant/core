"""Support for Imou devices."""

from collections.abc import Mapping
from typing import Any

from pyimouapi.device import ImouDeviceManager
from pyimouapi.ha_device import ImouHaDeviceManager
from pyimouapi.openapi import ImouOpenApiClient

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    API_URLS,
    CONF_API_URL,
    CONF_APP_ID,
    CONF_APP_SECRET,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import ImouConfigEntry, ImouDataUpdateCoordinator

# Entries saved before the Europe and North America hosts were corrected stored
# the region key of the other server. Swap those keys so the entry keeps the
# server it was already calling.
_LEGACY_REGION_SWAP = {"eu": "na", "na": "eu"}


async def async_migrate_entry(hass: HomeAssistant, entry: ImouConfigEntry) -> None:
    """Keep an existing entry on the server it was already calling."""
    if entry.minor_version < 2:
        data: Mapping[str, Any] = entry.data
        if (region := data.get(CONF_API_URL)) in _LEGACY_REGION_SWAP:
            data = {**data, CONF_API_URL: _LEGACY_REGION_SWAP[region]}
        hass.config_entries.async_update_entry(entry, data=data, minor_version=2)


async def async_setup_entry(hass: HomeAssistant, entry: ImouConfigEntry) -> None:
    """Set up Imou integration from a config entry."""
    imou_client = ImouOpenApiClient(
        entry.data[CONF_APP_ID],
        entry.data[CONF_APP_SECRET],
        API_URLS[entry.data[CONF_API_URL]],
        session=async_get_clientsession(hass),
    )
    device_manager = ImouDeviceManager(imou_client)
    imou_device_manager = ImouHaDeviceManager(device_manager)
    imou_coordinator = ImouDataUpdateCoordinator(hass, imou_device_manager, entry)
    # First refresh can arm countdown timers; register cleanup before that so a
    # failed setup still cancels them (async_unload_entry is not called then).
    entry.async_on_unload(imou_coordinator.countdown.async_unload)
    await imou_coordinator.async_config_entry_first_refresh()
    entry.runtime_data = imou_coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # DataUpdateCoordinator schedules periodic refreshes only when it has
    # listeners. With zero entities (e.g. an empty account at setup), register a
    # no-op listener so polling continues and later devices are discovered via
    # new_device_callbacks.
    @callback
    def _async_keep_polling() -> None:
        """Keep periodic polling when no entities are registered yet."""

    entry.async_on_unload(imou_coordinator.async_add_listener(_async_keep_polling))


async def async_unload_entry(hass: HomeAssistant, entry: ImouConfigEntry) -> None:
    """Handle removal of an entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    entry: ImouConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    coordinator = entry.runtime_data
    imou_device_keys = {
        identifier[1]
        for identifier in device_entry.identifiers
        if identifier[0] == DOMAIN
    }
    return not imou_device_keys.intersection(coordinator.devices_by_key)
