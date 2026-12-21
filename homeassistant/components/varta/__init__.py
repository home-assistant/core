"""The VARTA integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import VartaConfigEntry, VartaCoordinator

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: VartaConfigEntry) -> None:
    """Set up VARTA from a config entry."""
    coordinator = VartaCoordinator(hass, entry)
    entry.async_on_unload(coordinator.client.close)

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: VartaConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
