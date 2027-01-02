"""The Open ERZ integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import OpenERZConfigEntry, OpenERZCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: OpenERZConfigEntry) -> None:
    """Set up Open ERZ from a config entry."""
    coordinator = OpenERZCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: OpenERZConfigEntry) -> None:
    """Unload an Open ERZ config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
