"""The De Lijn integration."""

from pydelijn import DeLijnClient

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

PLATFORMS: list[Platform] = [Platform.SENSOR]

type DeLijnConfigEntry = ConfigEntry[DeLijnClient]


async def async_setup_entry(hass: HomeAssistant, entry: DeLijnConfigEntry) -> None:
    """Set up De Lijn from a config entry."""
    entry.runtime_data = DeLijnClient(
        entry.data[CONF_API_KEY], async_get_clientsession(hass)
    )
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: DeLijnConfigEntry) -> None:
    """Reload the entry when its stop subentries change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DeLijnConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
