"""The london_air component."""

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_LOCATIONS, CONFIG_ENTRY_VERSION, DOMAIN
from .coordinator import LondonAirConfigEntry, LondonAirCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]

_LOGGER = logging.getLogger(__package__)


async def async_setup_entry(hass: HomeAssistant, entry: LondonAirConfigEntry) -> None:
    """Set up London Air from a config entry."""
    coordinator = LondonAirCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: LondonAirConfigEntry) -> None:
    """Migrate a London Air config entry to the current version."""
    if entry.version != 1:
        return
    _LOGGER.debug(
        "Migrating %s config entry from version %s to version %s",
        DOMAIN,
        entry.version,
        CONFIG_ENTRY_VERSION,
    )
    hass.config_entries.async_update_entry(
        entry,
        data={},
        options={CONF_LOCATIONS: entry.data[CONF_LOCATIONS]},
        version=CONFIG_ENTRY_VERSION,
    )
    _LOGGER.info("Migration to version %s successful", CONFIG_ENTRY_VERSION)


async def async_unload_entry(hass: HomeAssistant, entry: LondonAirConfigEntry) -> None:
    """Unload a London Air config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
