"""The dwd_weather_warnings component."""

from dwdwfsapi import DwdWeatherWarningsAPI

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import CONF_REGION_IDENTIFIER, DOMAIN, PLATFORMS
from .coordinator import DwdWeatherWarningsConfigEntry, DwdWeatherWarningsCoordinator


async def async_migrate_entry(
    hass: HomeAssistant, entry: DwdWeatherWarningsConfigEntry
) -> None:
    """Migrate old config entries."""
    if entry.version < 2:
        unique_id = entry.unique_id
        title = entry.title
        if region_identifier := entry.data.get(CONF_REGION_IDENTIFIER):
            api = await hass.async_add_executor_job(
                DwdWeatherWarningsAPI, region_identifier
            )
            if api and api.warncell_id is not None:
                unique_id = str(api.warncell_id)
                title = api.warncell_name

        hass.config_entries.async_update_entry(
            entry, unique_id=unique_id, title=title, version=2
        )


async def async_setup_entry(
    hass: HomeAssistant, entry: DwdWeatherWarningsConfigEntry
) -> None:
    """Set up a config entry."""
    device_registry = dr.async_get(hass)
    if device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    ):
        device_registry.async_clear_config_entry(entry.entry_id, entry.domain)
    coordinator = DwdWeatherWarningsCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: DwdWeatherWarningsConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
