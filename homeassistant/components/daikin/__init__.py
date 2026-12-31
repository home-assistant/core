"""Platform for the Daikin AC."""

import asyncio
import logging

from aiohttp import ClientConnectionError
from aiohttp.web_exceptions import HTTPForbidden
from pydaikin.daikin_base import Appliance
from pydaikin.exceptions import DaikinException, DaikinUnsupportedError
from pydaikin.factory import DaikinFactory

from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_UUID,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.ssl import client_context_no_verify

from .const import DOMAIN, KEY_MAC, TIMEOUT_SEC
from .coordinator import DaikinConfigEntry, DaikinCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

PLATFORMS = [Platform.CLIMATE, Platform.SENSOR, Platform.SWITCH]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Daikin integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DaikinConfigEntry) -> None:
    """Establish connection with Daikin."""
    conf = entry.data
    # For backwards compat, set unique ID
    if entry.unique_id is None or ".local" in entry.unique_id:
        hass.config_entries.async_update_entry(entry, unique_id=conf[KEY_MAC])

    session = async_get_clientsession(hass)
    host = conf[CONF_HOST]
    try:
        async with asyncio.timeout(TIMEOUT_SEC):
            device: Appliance = await DaikinFactory(
                host,
                session,
                key=entry.data.get(CONF_API_KEY),
                uuid=entry.data.get(CONF_UUID),
                password=entry.data.get(CONF_PASSWORD),
                ssl_context=client_context_no_verify(),
            )
            # Optional diagnostic data (heat exchanger, fan, outdoor temperature
            # while off), only polled if the adapter supports it
            try:
                await device.enable_monitor_data()
            except HTTPForbidden:
                _LOGGER.debug("Monitor data refused by %s", host)
        _LOGGER.debug("Connection to %s successful", host)
    except HTTPForbidden as err:
        # Only an API key or a password can be wrong, other adapters have
        # nothing to enter again
        if not (conf.get(CONF_API_KEY) or conf.get(CONF_PASSWORD)):
            raise
        _LOGGER.debug("Credentials rejected by %s", host)
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
            translation_placeholders={"host": host},
        ) from err
    except TimeoutError as err:
        _LOGGER.debug("Connection to %s timed out in %s seconds", host, TIMEOUT_SEC)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        ) from err
    except ClientConnectionError as err:
        _LOGGER.debug("ClientConnectionError to %s", host)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        ) from err
    except DaikinUnsupportedError as err:
        _LOGGER.debug("Unsupported Daikin device at %s: %s", host, err)
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_device",
        ) from err
    except DaikinException as err:
        # DaikinException during factory/init almost always means the device is not
        # yet ready (e.g. "Empty values." when the unit hasn't finished booting),
        # so treat remaining factory-time DaikinExceptions as transient.
        _LOGGER.debug("DaikinException from %s: %s", host, err)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready",
            translation_placeholders={"host": host},
        ) from err

    coordinator = DaikinCoordinator(hass, entry, device)

    await coordinator.async_config_entry_first_refresh()

    await async_migrate_unique_id(hass, entry, device)

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: DaikinConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_unique_id(
    hass: HomeAssistant, config_entry: DaikinConfigEntry, device: Appliance
) -> None:
    """Migrate old entry."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    old_unique_id = config_entry.unique_id
    new_unique_id = device.mac
    new_mac = dr.format_mac(new_unique_id)
    new_name = device.values.get("name", "Daikin AC")

    @callback
    def _update_unique_id(entity_entry: er.RegistryEntry) -> dict[str, str] | None:
        """Update unique ID of entity entry."""
        return update_unique_id(entity_entry, new_unique_id)

    if new_unique_id == old_unique_id:
        return

    duplicate = dev_reg.async_get_device_by_connection(
        (CONNECTION_NETWORK_MAC, new_mac), config_entry.entry_id
    )

    # Remove duplicated device
    if duplicate is not None:
        _LOGGER.debug(
            "Removing duplicated device %s",
            duplicate.name,
        )

        # The automatic cleanup in entity registry is scheduled as a task, remove
        # the entities manually to avoid unique_id collision when the entities
        # are migrated.
        duplicate_entities = er.async_entries_for_device(ent_reg, duplicate.id, True)
        for entity in duplicate_entities:
            if entity.config_entry_id == config_entry.entry_id:
                ent_reg.async_remove(entity.entity_id)

        dev_reg.async_remove_device(duplicate.id)

    # Migrate devices
    for device_entry in dr.async_entries_for_config_entry(
        dev_reg, config_entry.entry_id
    ):
        for connection in device_entry.connections:
            if connection[1] == old_unique_id:
                mac_connection = {(CONNECTION_NETWORK_MAC, new_mac)}

                _LOGGER.debug(
                    "Migrating device %s connections to %s",
                    device_entry.name,
                    mac_connection,
                )
                dev_reg.async_update_device(
                    device_entry.id,
                    new_connections=device_entry.connections | mac_connection,
                )

        if device_entry.name is None:
            _LOGGER.debug(
                "Migrating device name to %s",
                new_name,
            )
            dev_reg.async_update_device(
                device_entry.id,
                name=new_name,
            )

        # Migrate entities
        await er.async_migrate_entries(hass, config_entry.entry_id, _update_unique_id)

        new_data = {**config_entry.data, KEY_MAC: dr.format_mac(new_unique_id)}

        hass.config_entries.async_update_entry(
            config_entry, unique_id=new_unique_id, data=new_data
        )


@callback
def update_unique_id(
    entity_entry: er.RegistryEntry, unique_id: str
) -> dict[str, str] | None:
    """Update unique ID of entity entry."""
    if entity_entry.unique_id.startswith(unique_id):
        # Already correct, nothing to do
        return None

    unique_id_parts = entity_entry.unique_id.split("-")
    unique_id_parts[0] = unique_id
    entity_new_unique_id = "-".join(unique_id_parts)

    _LOGGER.debug(
        "Migrating entity %s from %s to new id %s",
        entity_entry.entity_id,
        entity_entry.unique_id,
        entity_new_unique_id,
    )
    return {"new_unique_id": entity_new_unique_id}
