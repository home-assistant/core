"""The Kodi integration."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

from jsonrpc_base.jsonrpc import TransportError
from pykodi import CannotConnectError, InvalidAuthError, Kodi, get_kodi_connection
from pykodi.kodi import KodiHTTPConnection, KodiWSConnection

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from .const import CONF_WS_PORT, DOMAIN, SIGNAL_WS_CONNECTED, SIGNAL_WS_DISCONNECTED
from .issue import (
    DATA_YAML_NOTIFY,
    async_create_entry_disabled_issue,
    async_create_no_entry_issue,
    async_get_yaml_notify_configs,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

WEBSOCKET_WATCHDOG_INTERVAL = timedelta(seconds=10)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.MEDIA_PLAYER, Platform.NOTIFY]

type KodiConfigEntry = ConfigEntry[KodiRuntimeData]


@dataclass
class KodiRuntimeData:
    """Data class to hold Kodi runtime data."""

    connection: KodiHTTPConnection | KodiWSConnection
    kodi: Kodi


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the component."""
    async_setup_services(hass)
    yaml_configs = async_get_yaml_notify_configs(config)
    hass.data[DATA_YAML_NOTIFY] = yaml_configs
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    for yaml_config in yaml_configs:
        matching = [entry for entry in entries if yaml_config.matches(entry.data)]
        if not matching:
            async_create_no_entry_issue(hass, yaml_config)
        # Enabled entries create their issue when their notify entity is set up
        elif all(entry.disabled_by for entry in matching):
            async_create_entry_disabled_issue(hass, yaml_config, matching[0].title)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: KodiConfigEntry) -> None:
    """Set up Kodi from a config entry."""
    conn = get_kodi_connection(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_WS_PORT],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_SSL],
        session=async_get_clientsession(hass),
    )

    kodi = Kodi(conn)

    try:
        await conn.connect()
    except CannotConnectError:
        pass
    except InvalidAuthError as error:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="login_failed",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        ) from error

    async def _close(event):
        await conn.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _close))

    entry.runtime_data = KodiRuntimeData(connection=conn, kodi=kodi)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if conn.can_subscribe:
        _async_start_websocket_watchdog(hass, entry)


@callback
def _async_start_websocket_watchdog(
    hass: HomeAssistant, entry: KodiConfigEntry
) -> None:
    """Keep the websocket connected while the entry is loaded.

    The watchdog runs on the entry, not on an entity, because the media player
    and the notify entity both use the connection and each can be disabled.
    """
    conn = entry.runtime_data.connection
    kodi = entry.runtime_data.kodi
    connect_error = False

    async def _async_check_connection(*_: Any) -> None:
        nonlocal connect_error
        if not conn.connected:
            try:
                await conn.connect()
            except TransportError, CannotConnectError:
                if not connect_error:
                    connect_error = True
                    _LOGGER.warning("Unable to connect to Kodi via websocket")
                async_dispatcher_send(
                    hass, SIGNAL_WS_DISCONNECTED.format(entry.entry_id)
                )
                return
            connect_error = False
            async_dispatcher_send(hass, SIGNAL_WS_CONNECTED.format(entry.entry_id))
            return

        try:
            await kodi.ping()
        except TransportError, CannotConnectError:
            if not connect_error:
                connect_error = True
                _LOGGER.warning("Unable to ping Kodi via websocket")
            await conn.close()
            async_dispatcher_send(hass, SIGNAL_WS_DISCONNECTED.format(entry.entry_id))
        else:
            connect_error = False

    async def _async_start(_: HomeAssistant) -> None:
        await _async_check_connection()
        entry.async_on_unload(
            async_track_time_interval(
                hass, _async_check_connection, WEBSOCKET_WATCHDOG_INTERVAL
            )
        )

    entry.async_on_unload(async_at_started(hass, _async_start))


async def async_unload_entry(hass: HomeAssistant, entry: KodiConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.connection.close()
