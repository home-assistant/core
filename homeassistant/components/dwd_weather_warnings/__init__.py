"""The dwd_weather_warnings component."""

from dwdwfsapi import DwdWeatherWarningsAPI

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import (
    CONF_REGION_DEVICE_TRACKER,
    CONF_REGION_IDENTIFIER,
    DOMAIN,
    LOGGER,
    PLATFORMS,
)
from .coordinator import DwdWeatherWarningsConfigEntry, DwdWeatherWarningsCoordinator


async def async_migrate_entry(
    hass: HomeAssistant, entry: DwdWeatherWarningsConfigEntry
) -> None:
    """Migrate old config entries."""
    LOGGER.debug(
        "Migrating '%s' configuration from version %s.%s",
        entry.title,
        entry.version,
        entry.minor_version,
    )

    if entry.version < 2:
        if region_identifier := entry.data.get(CONF_REGION_IDENTIFIER):
            api = await hass.async_add_executor_job(
                DwdWeatherWarningsAPI, region_identifier
            )
            if api and api.warncell_id is not None:
                unique_id = str(api.warncell_id)
                if any(
                    existing_entry.entry_id != entry.entry_id
                    and existing_entry.unique_id == unique_id
                    for existing_entry in hass.config_entries.async_entries(DOMAIN)
                ):
                    raise ConfigEntryError(
                        translation_domain=DOMAIN,
                        translation_key="migration_duplicate",
                        translation_placeholders={"entry_title": entry.title},
                    )
                hass.config_entries.async_update_entry(
                    entry,
                    unique_id=unique_id,
                    title=api.warncell_name,
                    version=2,
                )
            else:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="migration_connection_error",
                )

        elif entry.data.get(CONF_REGION_DEVICE_TRACKER):
            hass.config_entries.async_update_entry(entry, version=2)

    LOGGER.debug(
        "Migration of '%s' configuration version %s.%s successful",
        entry.title,
        entry.version,
        entry.minor_version,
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
