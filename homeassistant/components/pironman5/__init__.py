"""The Pironman 5 integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import PironmanConfigEntry, PironmanCoordinator

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: PironmanConfigEntry) -> None:
    """Set up Pironman 5 from a config entry."""
    coordinator = PironmanCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: PironmanConfigEntry) -> None:
    """Unload a Pironman config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
