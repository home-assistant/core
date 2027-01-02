"""Support for ASUSWRT devices."""

from homeassistant.components.device_tracker import DOMAIN as TRACKER_DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_MODE, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.util import slugify

from .const import CONF_DNSMASQ, DOMAIN, MODE_AP
from .router import AsusWrtRouter, get_device_identifier

PLATFORMS = [Platform.DEVICE_TRACKER, Platform.SENSOR, Platform.SWITCH]

type AsusWrtConfigEntry = ConfigEntry[AsusWrtRouter]

_ENTITY_MIGRATION_ID = {
    "sensor_connected_device": "Devices Connected",
    "sensor_rx_bytes": "Download",
    "sensor_tx_bytes": "Upload",
    "sensor_rx_rates": "Download Speed",
    "sensor_tx_rates": "Upload Speed",
    "sensor_load_avg1": "Load Avg (1m)",
    "sensor_load_avg5": "Load Avg (5m)",
    "sensor_load_avg15": "Load Avg (15m)",
    "2.4GHz": "2.4GHz Temperature",
    "5.0GHz": "5GHz Temperature",
    "CPU": "CPU Temperature",
}


async def async_migrate_entry(hass: HomeAssistant, entry: AsusWrtConfigEntry) -> None:
    """Migrate old entry."""
    if entry.minor_version < 2:
        entity_reg = er.async_get(hass)
        router_unique_id = entry.unique_id or entry.entry_id

        @callback
        def _migrate_unique_id(
            entity_entry: er.RegistryEntry,
        ) -> dict[str, str] | None:
            if entity_entry.domain == TRACKER_DOMAIN:
                device_mac = dr.format_mac(entity_entry.unique_id)
                if device_mac == entity_entry.unique_id:
                    return None
                if entity_reg.async_get_entity_id(TRACKER_DOMAIN, DOMAIN, device_mac):
                    entity_reg.async_remove(entity_entry.entity_id)
                    return None
                return {"new_unique_id": device_mac}
            if entity_entry.unique_id.startswith(DOMAIN):
                for new_id, old_id in _ENTITY_MIGRATION_ID.items():
                    if entity_entry.unique_id.endswith(old_id):
                        return {
                            "new_unique_id": slugify(f"{router_unique_id}_{new_id}")
                        }
            return None

        await er.async_migrate_entries(hass, entry.entry_id, _migrate_unique_id)
        hass.config_entries.async_update_entry(entry, minor_version=2)

    if entry.minor_version < 3:
        # Remove the options without effect
        options = dict(entry.options)
        options.pop("interface", None)
        if entry.data.get(CONF_MODE) == MODE_AP:
            options.pop(CONF_DNSMASQ, None)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=3)


async def async_setup_entry(hass: HomeAssistant, entry: AsusWrtConfigEntry) -> None:
    """Set up AsusWrt platform."""

    router = AsusWrtRouter(hass, entry)
    await router.setup()

    router.async_on_close(entry.add_update_listener(update_listener))

    async def async_close_connection(event: Event) -> None:
        """Close AsusWrt connection on HA Stop."""
        await router.close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_close_connection)
    )

    entry.runtime_data = router

    # Clients link to the router as their via device, so it must exist first
    dr.async_get(hass).async_get_or_create_from_info(
        config_entry_id=entry.entry_id, device_info=router.device_info
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: AsusWrtConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    router = entry.runtime_data
    await router.close()


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: AsusWrtConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Remove a client device which is not connected to the router."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    if get_device_identifier(config_entry) in device_entry.identifiers:
        return False
    # Clients are restored from trackers, which are removed with the device
    if config_entry.state is not ConfigEntryState.LOADED:
        return True
    router = config_entry.runtime_data
    macs = {
        mac
        for connection_type, mac in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    }
    if any((device := router.devices.get(mac)) and device.is_connected for mac in macs):
        return False
    for mac in macs:
        router.async_forget_device(mac)
    return True


async def update_listener(hass: HomeAssistant, entry: AsusWrtConfigEntry) -> None:
    """Reload when the connection data or options requiring a reload change."""
    router = entry.runtime_data

    if router.update_options(entry.options) or router.data_changed(entry.data):
        await hass.config_entries.async_reload(entry.entry_id)
