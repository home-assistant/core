"""Component for the Slide local API."""

from homeassistant.const import CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .coordinator import SlideConfigEntry, SlideCoordinator

PLATFORMS = [Platform.BUTTON, Platform.COVER, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: SlideConfigEntry) -> None:
    """Set up the slide_local integration."""

    coordinator = SlideCoordinator(hass, entry)
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    # Remove entity-free stale devices left by IP address changes.
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if (
            dr.CONNECTION_NETWORK_MAC,
            entry.data[CONF_MAC],
        ) not in device.connections and not er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        ):
            device_registry.async_remove_device(device.id)

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: SlideConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
