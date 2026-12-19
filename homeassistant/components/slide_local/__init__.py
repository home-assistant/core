"""Component for the Slide local API."""

from homeassistant.const import CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import SlideConfigEntry, SlideCoordinator

PLATFORMS = [Platform.BUTTON, Platform.COVER, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: SlideConfigEntry) -> None:
    """Set up the slide_local integration."""

    coordinator = SlideCoordinator(hass, entry)

    await coordinator.async_config_entry_first_refresh()
    if entry.data[CONF_MAC] != coordinator.mac:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MAC: coordinator.mac}
        )

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: SlideConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SlideConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow removal of a device with a different MAC from the configured Slide."""
    if not isinstance(device_entry, dr.DeviceEntry):
        return False

    macs = {
        dr.format_mac(address)
        for connection_type, address in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    }
    if not macs:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cannot_remove_device_without_mac",
        )

    expected_macs = {dr.format_mac(config_entry.data[CONF_MAC])}
    if config_entry.unique_id:
        expected_macs.add(dr.format_mac(config_entry.unique_id))
    if not macs.isdisjoint(expected_macs):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cannot_remove_configured_device",
        )
    return True
