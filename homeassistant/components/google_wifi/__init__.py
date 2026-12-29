"""The google_wifi component."""

from googlewifiapi import GoogleWifiAPI

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .coordinator import GoogleWifiCoordinator

_PLATFORMS = [Platform.SENSOR, Platform.UPDATE]
_LEGACY_SENSOR_KEYS = ("current_version", "new_version")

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
    status = coordinator.data
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer="Google",
        model_id=status.system.model_id,
        name=entry.title,
        sw_version=status.software.software_version,
    )

    @callback
    def _async_update_device() -> None:
        """Keep the device model and firmware version current."""
        if coordinator.last_update_success and (
            device := device_registry.async_get_device_by_identifier(
                (DOMAIN, entry.entry_id), entry.entry_id
            )
        ):
            current = coordinator.data
            device_registry.async_update_device(
                device.id,
                model_id=current.system.model_id,
                sw_version=current.software.software_version,
            )

    entry.async_on_unload(coordinator.async_add_listener(_async_update_device))

    entity_registry = er.async_get(hass)
    for key in _LEGACY_SENSOR_KEYS:
        if entity_id := entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{entry.entry_id}_{key}"
        ):
            entity_registry.async_remove(entity_id)

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GoogleWifiConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)
