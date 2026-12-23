"""The OpenWrt (ubus) integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .coordinator import (
    SIGNAL_CLIENTS_UPDATED,
    UbusConfigEntry,
    UbusDataUpdateCoordinator,
    async_get_ubus_data,
)

PLATFORMS = [Platform.DEVICE_TRACKER]


async def async_setup_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Set up ubus from a config entry."""
    coordinator = UbusDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    data = async_get_ubus_data(hass)
    data.coordinators[entry.entry_id] = coordinator

    @callback
    def _async_remove_coordinator() -> None:
        del data.coordinators[entry.entry_id]
        # The entity registry keeps the trackers of the entry owned by it.
        for mac in [m for m, owner in data.owners.items() if owner == entry.entry_id]:
            del data.owners[mac]
        async_dispatcher_send(hass, SIGNAL_CLIENTS_UPDATED)

    @callback
    def _async_clients_updated() -> None:
        async_dispatcher_send(hass, SIGNAL_CLIENTS_UPDATED)

    # Registered first, so it runs after the platform stopped listening.
    entry.async_on_unload(_async_remove_coordinator)
    entry.async_on_unload(coordinator.async_add_listener(_async_clients_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Other entries may own trackers of clients only this entry sees.
    async_dispatcher_send(hass, SIGNAL_CLIENTS_UPDATED)


async def async_unload_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: UbusConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allow removing a client device which no loaded entry sees connected."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    connected = {dr.format_mac(mac) for mac in async_get_ubus_data(hass).clients}
    return not any(
        connection in connected
        for connection_type, connection in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    )
