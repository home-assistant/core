"""The google_wifi component."""

from googlewifiapi import GoogleWifiAPI

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .coordinator import GoogleWifiCoordinator

_PLATFORMS = [Platform.SENSOR]

type GoogleWifiConfigEntry = ConfigEntry[GoogleWifiCoordinator]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoogleWifiConfigEntry,
) -> None:
    """Set up Google Wifi from a config entry."""
    api = GoogleWifiAPI(entry.data[CONF_HOST], sess=async_get_clientsession(hass))
    coordinator = GoogleWifiCoordinator(hass, config_entry=entry, api=api)

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    device_registry = dr.async_get(hass)

    @callback
    def _async_register_device() -> None:
        """Register the router and keep its firmware version current."""
        if not coordinator.last_update_success:
            return
        status = coordinator.data
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer="Google",
            model_id=status.system.model_id,
            name=entry.title,
            sw_version=status.software.software_version,
        )

    _async_register_device()
    entry.async_on_unload(coordinator.async_add_listener(_async_register_device))

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GoogleWifiConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)
