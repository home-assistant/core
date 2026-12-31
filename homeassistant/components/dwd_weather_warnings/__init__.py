"""The dwd_weather_warnings component."""

from functools import partial
from typing import TYPE_CHECKING

from dwdwfsapi import DwdWeatherWarningsAPI

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    ADVANCE_WARNING_SENSOR,
    CONF_REGION_DEVICE_TRACKER,
    CONF_REGION_IDENTIFIER,
    CURRENT_WARNING_SENSOR,
    DEFAULT_TIMEOUT,
    DOMAIN,
    LOGGER,
    PLATFORMS,
)
from .coordinator import DwdWeatherWarningsConfigEntry, DwdWeatherWarningsCoordinator


def _migrate_registry_ids(
    hass: HomeAssistant,
    entry_id: str,
    old_unique_id: str,
    new_unique_id: str,
) -> None:
    """Migrate sensor and device registry IDs."""
    entity_registry = er.async_get(hass)
    sensor_migrations = {
        f"{old_unique_id}-{sensor_key}": f"{new_unique_id}-{sensor_key}"
        for sensor_key in (CURRENT_WARNING_SENSOR, ADVANCE_WARNING_SENSOR)
    }
    for entity_entry in er.async_entries_for_config_entry(entity_registry, entry_id):
        if (
            new_entity_unique_id := sensor_migrations.get(entity_entry.unique_id)
        ) is not None:
            entity_registry.async_update_entity(
                entity_entry.entity_id,
                new_unique_id=new_entity_unique_id,
            )

    device_registry = dr.async_get(hass)
    for device_entry in dr.async_entries_for_config_entry(device_registry, entry_id):
        identifiers = {
            (DOMAIN, new_unique_id)
            if domain == DOMAIN and identifier == old_unique_id
            else (domain, identifier)
            for domain, identifier in device_entry.identifiers
        }
        if identifiers != device_entry.identifiers:
            device_registry.async_update_device(
                device_entry.id, new_identifiers=identifiers
            )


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
                partial(
                    DwdWeatherWarningsAPI,
                    identifier=region_identifier,
                    timeout=DEFAULT_TIMEOUT,
                )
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
                old_unique_id = entry.unique_id
                if TYPE_CHECKING:
                    assert old_unique_id

                if old_unique_id != unique_id:
                    _migrate_registry_ids(
                        hass, entry.entry_id, old_unique_id, unique_id
                    )
                hass.config_entries.async_update_entry(
                    entry,
                    unique_id=unique_id,
                    title=(
                        api.warncell_name
                        if entry.title == region_identifier
                        else entry.title
                    ),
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
