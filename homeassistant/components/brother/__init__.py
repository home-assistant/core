"""The Brother component."""

import logging

from brother import Brother, SnmpError

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.snmp import async_get_snmp_engine
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TYPE, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_COMMUNITY,
    DEFAULT_COMMUNITY,
    DEFAULT_PORT,
    DOMAIN,
    SECTION_ADVANCED_SETTINGS,
)
from .coordinator import BrotherConfigEntry, BrotherDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: BrotherConfigEntry) -> None:
    """Set up Brother from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[SECTION_ADVANCED_SETTINGS][CONF_PORT]
    community = entry.data[SECTION_ADVANCED_SETTINGS][CONF_COMMUNITY]
    printer_type = entry.data[CONF_TYPE]

    snmp_engine = await async_get_snmp_engine(hass)
    try:
        brother = await Brother.create(
            host, port, community, printer_type=printer_type, snmp_engine=snmp_engine
        )
    except (ConnectionError, SnmpError, TimeoutError) as error:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={
                "device": entry.title,
                "error": repr(error),
            },
        ) from error

    coordinator = BrotherDataUpdateCoordinator(hass, entry, brother)
    await coordinator.async_config_entry_first_refresh()

    if brother.serial.lower() != entry.unique_id:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="serial_mismatch",
            translation_placeholders={
                "device": entry.title,
            },
        )

    # An interrupted upgrade can save entry version 1.3 without the registry rename.
    _async_migrate_counter_unique_id(hass, entry)

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: BrotherConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: BrotherConfigEntry) -> None:
    """Migrate an old entry."""
    if entry.version == 1 and entry.minor_version < 2:
        new_data = entry.data.copy()
        new_data[SECTION_ADVANCED_SETTINGS] = {
            CONF_PORT: DEFAULT_PORT,
            CONF_COMMUNITY: DEFAULT_COMMUNITY,
        }
        hass.config_entries.async_update_entry(entry, data=new_data, minor_version=2)

    if entry.version == 1 and entry.minor_version < 3:
        _async_migrate_counter_unique_id(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=3)

    _LOGGER.info(
        "Migration to configuration version %s.%s successful",
        entry.version,
        entry.minor_version,
    )


@callback
def _async_migrate_counter_unique_id(
    hass: HomeAssistant, entry: BrotherConfigEntry
) -> None:
    """Migrate the unique ID of the renamed black and white counter."""
    entity_registry = er.async_get(hass)
    old_unique_id = f"{entry.unique_id}_b/w_counter"
    new_unique_id = f"{entry.unique_id}_bw_counter"
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, old_unique_id
    )
    # Downgrading and upgrading again can leave both unique IDs registered.
    if entity_id is None or entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, new_unique_id
    ):
        return

    _LOGGER.debug(
        "Migrating entity %s from old unique ID '%s' to new unique ID '%s'",
        entity_id,
        old_unique_id,
        new_unique_id,
    )
    entity_registry.async_update_entity(entity_id, new_unique_id=new_unique_id)
