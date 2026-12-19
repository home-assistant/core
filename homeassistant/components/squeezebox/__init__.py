"""The Squeezebox integration."""

import asyncio
from asyncio import timeout
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
import logging

from pysqueezebox import Player, Server

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    AnyDeviceEntry,
    DeviceEntryType,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_HTTPS,
    DISCOVERY_INTERVAL,
    DOMAIN,
    SERVER_MANUFACTURER,
    SERVER_MODEL,
    SERVER_MODEL_ID,
    SIGNAL_PLAYER_DISCOVERED,
    SIGNAL_PLAYER_REDISCOVERED,
    STATUS_API_TIMEOUT,
    STATUS_QUERY_LIBRARYNAME,
    STATUS_QUERY_MAC,
    STATUS_QUERY_UUID,
    STATUS_QUERY_VERSION,
)
from .coordinator import (
    LMSStatusDataUpdateCoordinator,
    SqueezeBoxPlayerUpdateCoordinator,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

SQUEEZEBOX_HASS_DATA: HassKey[asyncio.Task] = HassKey(DOMAIN)


@dataclass
class SqueezeboxData:
    """SqueezeboxData data class."""

    coordinator: LMSStatusDataUpdateCoordinator
    server: Server
    player_coordinators: dict[str, SqueezeBoxPlayerUpdateCoordinator] = field(
        default_factory=dict
    )
    known_player_ids: set[str] = field(default_factory=set)


type SqueezeboxConfigEntry = ConfigEntry[SqueezeboxData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SqueezeboxConfigEntry) -> None:
    """Set up an LMS Server from a config entry."""
    config = entry.data
    session = async_get_clientsession(hass)
    _LOGGER.debug(
        "Reached async_setup_entry for host=%s(%s)", config[CONF_HOST], entry.entry_id
    )

    username = config.get(CONF_USERNAME)
    password = config.get(CONF_PASSWORD)
    https = config.get(CONF_HTTPS, False)
    host = config[CONF_HOST]
    port = config[CONF_PORT]

    lms = Server(session, host, port, username, password, https=https)
    _LOGGER.debug("LMS object for %s", lms)

    try:
        async with timeout(STATUS_API_TIMEOUT):
            status = await lms.async_query(
                "serverstatus", "-", "-", "prefs:libraryname"
            )
    except TimeoutError as err:  # Specifically catch timeout
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="init_timeout",
            translation_placeholders={
                "host": str(host),
            },
        ) from err

    if not status:
        # pysqueezebox's async_query returns None on various issues,
        # including HTTP errors where it sets lms.http_status.

        if lms.http_status == HTTPStatus.UNAUTHORIZED:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="init_auth_failed",
                translation_placeholders={
                    "host": str(host),
                },
            )

        # For other errors where status is None
        # (e.g., server error, connection refused by server)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="init_get_status_failed",
            translation_placeholders={
                "host": str(host),
                "http_status": str(lms.http_status),
            },
        )

    # If we are here, status is a valid dictionary
    _LOGGER.debug("LMS Status for setup  = %s", status)

    # Check for essential keys in status before using them
    if STATUS_QUERY_UUID not in status:
        # This is a non-recoverable error with the current server response
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="init_missing_uuid",
            translation_placeholders={
                "host": str(host),
            },
        )

    lms.uuid = status[STATUS_QUERY_UUID]
    _LOGGER.debug("LMS %s = '%s' with uuid = %s ", lms.name, host, lms.uuid)
    lms.name = (
        (STATUS_QUERY_LIBRARYNAME in status and status[STATUS_QUERY_LIBRARYNAME])
        and status[STATUS_QUERY_LIBRARYNAME]
    ) or host
    version = (STATUS_QUERY_VERSION in status and status[STATUS_QUERY_VERSION]) or None
    device_info = dr.DeviceInfo(
        identifiers={(DOMAIN, lms.uuid)},
        name=lms.name,
        manufacturer=SERVER_MANUFACTURER,
        model=SERVER_MODEL,
        model_id=SERVER_MODEL_ID,
        sw_version=version,
        entry_type=DeviceEntryType.SERVICE,
    )
    # mac can be missing
    if STATUS_QUERY_MAC in status:
        device_info.connections = {(CONNECTION_NETWORK_MAC, status[STATUS_QUERY_MAC])}

    device_registry = dr.async_get(hass)
    device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id, device_info=device_info
    )
    _LOGGER.debug("LMS Device %s", device)

    server_coordinator = LMSStatusDataUpdateCoordinator(hass, entry, lms)

    entry.runtime_data = SqueezeboxData(coordinator=server_coordinator, server=lms)
    cancel_discovery: CALLBACK_TYPE | None = None
    discovery_stopped = False

    @callback
    def _stop_player_discovery() -> None:
        nonlocal discovery_stopped
        discovery_stopped = True
        if cancel_discovery is not None:
            cancel_discovery()

    entry.async_on_unload(_stop_player_discovery)

    async def _player_discovery(now: datetime | None = None) -> None:
        """Discover squeezebox players by polling server."""
        nonlocal cancel_discovery

        async def _discovered_player(player: Player) -> None:
            """Handle a (re)discovered player."""
            if player.player_id in entry.runtime_data.known_player_ids:
                player_coordinator = entry.runtime_data.player_coordinators[
                    player.player_id
                ]
                if player_coordinator.available:
                    return
                # Update the coordinator's player instead of the new instance, so
                # pysqueezebox only fetches the full playlist when it has changed
                await player_coordinator.player.async_update()
                async_dispatcher_send(
                    hass,
                    SIGNAL_PLAYER_REDISCOVERED + entry.entry_id,
                    player.player_id,
                    player_coordinator.player.connected,
                )
            else:
                _LOGGER.debug("Adding new entity: %s", player)
                player_coordinator = SqueezeBoxPlayerUpdateCoordinator(
                    hass, entry, player, lms.uuid
                )
                await player_coordinator.async_refresh()
                entry.runtime_data.player_coordinators[player.player_id] = (
                    player_coordinator
                )
                entry.runtime_data.known_player_ids.add(player.player_id)
                async_dispatcher_send(
                    hass, SIGNAL_PLAYER_DISCOVERED + entry.entry_id, player_coordinator
                )

        players = await lms.async_get_players()
        if discovery_stopped:
            return

        if players:
            for player in players:
                hass.async_create_task(_discovered_player(player))

        cancel_discovery = async_call_later(hass, DISCOVERY_INTERVAL, _player_discovery)

    await server_coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _LOGGER.debug(
        "Adding player discovery job for LMS server: %s", entry.data[CONF_HOST]
    )
    entry.async_create_background_task(
        hass, _player_discovery(), "squeezebox.media_player.player_discovery"
    )


async def async_unload_entry(hass: HomeAssistant, entry: SqueezeboxConfigEntry) -> None:
    """Unload a config entry."""
    # Stop player discovery task for this config entry.
    _LOGGER.debug(
        "Reached async_unload_entry for LMS=%s(%s)",
        entry.runtime_data.server.name or "Unknown",
        entry.entry_id,
    )

    # Stop server discovery task if this is the last config entry.
    current_entries = hass.config_entries.async_entries(DOMAIN)
    if len(current_entries) == 1 and current_entries[0] == entry:
        _LOGGER.debug("Stopping server discovery task")
        hass.data[SQUEEZEBOX_HASS_DATA].cancel()
        hass.data.pop(SQUEEZEBOX_HASS_DATA)

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SqueezeboxConfigEntry,
    device_entry: AnyDeviceEntry,
) -> bool:
    """Allow removal of a Squeezebox player only if its coordinator is unavailable."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    if device_entry.entry_type is DeviceEntryType.SERVICE:
        raise HomeAssistantError(
            f"Cannot remove Lyrion Music Server '{device_entry.name}' directly. "
            "Please delete the associated config entry instead."
        )

    player_id = next(
        (id_ for domain, id_ in device_entry.identifiers if domain == DOMAIN), None
    )

    if not player_id:
        return False  # Not a Squeezebox device

    coordinator = config_entry.runtime_data.player_coordinators.get(player_id)

    if coordinator is None:
        return True

    if coordinator.available:
        raise HomeAssistantError(
            f"Cannot remove Squeezebox player '{coordinator.player_uuid}' "
            "because it is currently online."
        )

    return True
