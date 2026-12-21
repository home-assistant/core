"""Zerproc lights integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

PLATFORMS = [Platform.LIGHT]

type ZerprocConfigEntry = ConfigEntry[set[str]]


async def async_setup_entry(hass: HomeAssistant, entry: ZerprocConfigEntry) -> None:
    """Set up Zerproc from a config entry."""
    entry.runtime_data = set()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ZerprocConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
