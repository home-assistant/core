"""The System Bridge integration."""

import asyncio
import logging
from typing import TYPE_CHECKING

from packaging.version import parse as parse_version
from systembridgeconnector.exceptions import (
    AuthenticationException,
    ConnectionClosedException,
    ConnectionErrorException,
    DataMissingException,
)
from systembridgeconnector.http_client import HTTPClient
from systembridgeconnector.keys import is_client_key
from systembridgeconnector.models.modules import Module
from systembridgeconnector.version import Version

from homeassistant.const import (
    CONF_API_KEY,
    CONF_ENTITY_ID,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    CONF_TOKEN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    discovery,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.typing import ConfigType

from .config_flow import async_get_key_client
from .const import (
    AUDIO_MIN_VERSION,
    DATA_WAIT_TIMEOUT,
    DOMAIN,
    MODULES,
    SERVICES_MIN_VERSION,
)
from .coordinator import SystemBridgeConfigEntry, SystemBridgeDataUpdateCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.MEDIA_PLAYER,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the System Bridge services."""

    async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SystemBridgeConfigEntry,
) -> None:
    """Set up System Bridge from a config entry."""

    # Check version before initialising
    version = Version(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_TOKEN],
        session=async_get_clientsession(hass),
    )
    supported = False
    try:
        async with asyncio.timeout(DATA_WAIT_TIMEOUT):
            supported = await version.check_supported()
    except AuthenticationException as exception:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="authentication_failed",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception
    except (ConnectionClosedException, ConnectionErrorException) as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_failed",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception
    except TimeoutError as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="timeout",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception

    unsupported_issue_id = f"system_bridge_{entry.entry_id}_unsupported_version"
    # If not supported, create an issue and raise ConfigEntryNotReady
    if not supported:
        async_create_issue(
            hass=hass,
            domain=DOMAIN,
            issue_id=unsupported_issue_id,
            config_entry_id=entry.entry_id,
            translation_key="unsupported_version",
            translation_placeholders={"host": entry.data[CONF_HOST]},
            severity=IssueSeverity.ERROR,
            is_fixable=False,
        )
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="unsupported_version",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        )
    # The host has been updated since the issue was raised
    async_delete_issue(hass, DOMAIN, unsupported_issue_id)

    if not is_client_key(entry.data[CONF_TOKEN]):
        await _async_exchange_token(hass, entry)

    coordinator = SystemBridgeDataUpdateCoordinator(
        hass,
        _LOGGER,
        entry=entry,
    )

    try:
        async with asyncio.timeout(DATA_WAIT_TIMEOUT):
            await coordinator.async_get_data(MODULES)
            if (
                (system := coordinator.data.system) is not None
                and system.version is not None
                and parse_version(system.version).release >= AUDIO_MIN_VERSION
            ):
                try:
                    await coordinator.async_get_data([Module.AUDIO])
                except DataMissingException:
                    _LOGGER.debug("No audio data yet, it will come from the listener")
            if (
                (system := coordinator.data.system) is not None
                and system.version is not None
                and parse_version(system.version).release >= SERVICES_MIN_VERSION
            ):
                try:
                    await coordinator.async_get_data([Module.SERVICES])
                except DataMissingException:
                    _LOGGER.debug(
                        "No services data yet, it will come from the listener"
                    )
    except AuthenticationException as exception:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="authentication_failed",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception
    except (ConnectionClosedException, ConnectionErrorException) as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_failed",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception
    except (DataMissingException, TimeoutError) as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="timeout",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception

    if coordinator.data.system is None:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="no_data_received",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        )

    # Fetch initial data so we have data when entities subscribe
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Set up legacy notify platform
    hass.async_create_task(
        discovery.async_load_platform(
            hass,
            Platform.NOTIFY,
            DOMAIN,
            {
                CONF_NAME: f"{DOMAIN}_{coordinator.data.system.hostname}",
                CONF_ENTITY_ID: entry.entry_id,
            },
            {},
        )
    )


async def _async_exchange_token(
    hass: HomeAssistant, entry: SystemBridgeConfigEntry
) -> None:
    """Trade the shared token from before keys for this Home Assistant's key."""
    http_client = HTTPClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_TOKEN],
        session=async_get_clientsession(hass),
    )
    try:
        async with asyncio.timeout(DATA_WAIT_TIMEOUT):
            new_key = await http_client.exchange_key(await async_get_key_client(hass))
    except AuthenticationException as exception:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="authentication_failed",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception
    except ConnectionErrorException as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_failed",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception
    except TimeoutError as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="timeout",
            translation_placeholders={
                "title": entry.title,
                "host": entry.data[CONF_HOST],
            },
        ) from exception

    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_TOKEN: new_key.key}
    )


async def async_unload_entry(
    hass: HomeAssistant, entry: SystemBridgeConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: SystemBridgeConfigEntry
) -> None:
    """Migrate old entry."""
    _LOGGER.debug(
        "Migrating from version %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    if config_entry.minor_version < 2:
        # Migrate to CONF_TOKEN, which was added in 1.2

        new_data = dict(config_entry.data)
        new_data.setdefault(CONF_TOKEN, config_entry.data.get(CONF_API_KEY))

        hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            minor_version=2,
        )

        _LOGGER.debug(
            "Migration to version %s.%s successful",
            config_entry.version,
            config_entry.minor_version,
        )

    if config_entry.minor_version < 3:
        # Migrate entity unique id

        if TYPE_CHECKING:
            assert config_entry.unique_id

        ent_reg = er.async_get(hass)
        for entity_entry in er.async_entries_for_config_entry(
            ent_reg, config_entry.entry_id
        ):
            if not entity_entry.unique_id.startswith(config_entry.data[CONF_HOST]):
                continue

            ent_reg.async_update_entity(
                entity_entry.entity_id,
                new_unique_id=(
                    config_entry.unique_id
                    + entity_entry.unique_id[len(config_entry.data[CONF_HOST]) :]
                ),
            )

        hass.config_entries.async_update_entry(config_entry, minor_version=3)
