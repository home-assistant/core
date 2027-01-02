"""The JustNimbus integration."""

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from .const import CONF_ZIP_CODE, PLATFORMS
from .coordinator import (
    JustNimbusConfigEntry,
    JustNimbusCoordinator,
    JustNimbusDataCoordinator,
    JustNimbusLocalCoordinator,
)


async def async_setup_entry(hass: HomeAssistant, entry: JustNimbusConfigEntry) -> None:
    """Set up JustNimbus from a config entry."""
    coordinator: JustNimbusDataCoordinator
    if CONF_HOST in entry.data:
        coordinator = JustNimbusLocalCoordinator(hass, entry)
    elif CONF_ZIP_CODE in entry.data:
        coordinator = JustNimbusCoordinator(hass, entry)
    else:
        raise ConfigEntryAuthFailed

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: JustNimbusConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
