"""The Meraki integration."""

from contextlib import AsyncExitStack

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    AnyDeviceEntry,
    DeviceEntry,
)

from .api import async_create_client
from .coordinator import MerakiConfigEntry, MerakiDataUpdateCoordinator

PLATFORMS: list[Platform] = [Platform.DEVICE_TRACKER]


async def async_setup_entry(hass: HomeAssistant, entry: MerakiConfigEntry) -> None:
    """Set up Meraki from a config entry."""
    # The client only closes its connections when used as a context manager.
    stack = AsyncExitStack()
    entry.async_on_unload(stack.aclose)
    client = await stack.enter_async_context(
        await async_create_client(hass, entry.data[CONF_API_KEY])
    )

    # Config entries are not unloaded when Home Assistant stops.
    async def _async_close(_: Event) -> None:
        await stack.aclose()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close)
    )

    coordinator = MerakiDataUpdateCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: MerakiConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: MerakiConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allow removing the device of a client unless it is tracked and listed."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    coordinator = entry.runtime_data
    # The integration only creates devices of clients, which are not child devices.
    macs = (
        {
            mac
            for connection_type, mac in device_entry.connections
            if connection_type == CONNECTION_NETWORK_MAC
        }
        if isinstance(device_entry, DeviceEntry)
        else set()
    )
    if any(
        (client := coordinator.data.clients.get(mac)) is not None
        and coordinator.is_tracked(client)
        for mac in macs
    ):
        return False
    # The client gets a tracker again if it connects later.
    coordinator.tracked_macs.difference_update(macs)
    return True
