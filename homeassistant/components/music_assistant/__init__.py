"""Music Assistant (music-assistant.io) integration."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from music_assistant_client import MusicAssistantClient
from music_assistant_client.exceptions import (
    CannotConnect,
    InvalidServerVersion,
    MusicAssistantClientException,
)
from music_assistant_models.config_entries import PlayerConfig
from music_assistant_models.enums import EventType
from music_assistant_models.errors import (
    ActionUnavailable,
    AuthenticationFailed,
    AuthenticationRequired,
    InvalidToken,
    MusicAssistantError,
)
from music_assistant_models.player import Player

from homeassistant.config_entries import (
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import CONF_TOKEN, CONF_URL, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    discovery_flow,
)
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.service_info.mcp import MCPServerDiscoveryInfo

from .app import async_check_app_running
from .const import ATTR_CONF_EXPOSE_PLAYER_TO_HA, DASHBOARD_ID_PREFIX, DOMAIN, LOGGER
from .helpers import async_get_mass_session, get_music_assistant_client
from .services import async_setup_services

if TYPE_CHECKING:
    from music_assistant_models.event import MassEvent

    from homeassistant.helpers.typing import ConfigType

PLATFORMS = [
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
]

CONNECT_TIMEOUT = 10
LISTEN_READY_TIMEOUT = 30

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type MusicAssistantConfigEntry = ConfigEntry[MusicAssistantEntryData]
type PlayerCallback = Callable[[str], None]


@dataclass(frozen=True, kw_only=True)
class PlatformHandlers:
    """Callbacks a platform registers for player events."""

    add_player: PlayerCallback
    remove_player: PlayerCallback | None = None
    update_player_options: PlayerCallback | None = None


@dataclass
class MusicAssistantEntryData:
    """Hold Mass data for the config entry."""

    mass: MusicAssistantClient
    listen_task: asyncio.Task
    discovered_players: set[str] = field(default_factory=set)
    platform_handlers: dict[Platform, PlatformHandlers] = field(default_factory=dict)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Music Assistant component."""
    async_setup_services(hass)

    return True


async def async_setup_entry(  # noqa: C901
    hass: HomeAssistant, entry: MusicAssistantConfigEntry
) -> None:
    """Set up Music Assistant from a config entry."""
    http_session = async_get_mass_session(hass)
    mass_url = entry.data[CONF_URL]
    # Get token from config entry (for schema >= AUTH_SCHEMA_VERSION)
    token = entry.data.get(CONF_TOKEN)
    mass = MusicAssistantClient(mass_url, http_session, token=token)

    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await mass.connect()
    except (TimeoutError, CannotConnect) as err:
        async_check_app_running(hass, mass_url)
        raise ConfigEntryNotReady(
            f"Failed to connect to music assistant server {mass_url}"
        ) from err
    except InvalidServerVersion as err:
        async_create_issue(
            hass,
            DOMAIN,
            f"invalid_server_version_{entry.entry_id}",
            config_entry_id=entry.entry_id,
            is_fixable=False,
            severity=IssueSeverity.ERROR,
            translation_key="invalid_server_version",
        )
        raise ConfigEntryNotReady(f"Invalid server version: {err}") from err
    except (AuthenticationRequired, AuthenticationFailed, InvalidToken) as err:
        assert mass.server_info is not None
        # Users cannot reauthenticate when running as Home Assistant addon,
        # so raising ConfigEntryAuthFailed in that case would be incorrect.
        # Instead we should wait until the addon discovery is completed,
        # as that will set up authentication and reload the entry automatically.
        if mass.server_info.homeassistant_addon:
            raise ConfigEntryError(
                "Authentication failed, addon discovery not completed yet"
            ) from err
        raise ConfigEntryAuthFailed(
            f"Authentication failed for {mass_url}: {err}"
        ) from err
    except MusicAssistantClientException as err:
        raise ConfigEntryNotReady(
            f"Failed to connect to music assistant server {mass_url}: {err}"
        ) from err
    except MusicAssistantError as err:
        # pylint: disable-next=home-assistant-log-and-raise
        LOGGER.exception("Failed to connect to music assistant server", exc_info=err)
        raise ConfigEntryNotReady(
            f"Unknown error connecting to the Music Assistant server {mass_url}"
        ) from err

    async_delete_issue(hass, DOMAIN, f"invalid_server_version_{entry.entry_id}")

    async def on_hass_stop(event: Event) -> None:
        """Handle incoming stop event from Home Assistant."""
        await mass.disconnect()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_hass_stop)
    )

    # launch the music assistant client listen task in the background
    # use the init_ready event to wait until initialization is done
    init_ready = asyncio.Event()
    listen_task = asyncio.create_task(_client_listen(hass, entry, mass, init_ready))

    try:
        async with asyncio.timeout(LISTEN_READY_TIMEOUT):
            await init_ready.wait()
    except TimeoutError as err:
        listen_task.cancel()
        raise ConfigEntryNotReady("Music Assistant client not ready") from err

    # store the listen task and mass client in the entry data
    entry.runtime_data = MusicAssistantEntryData(mass, listen_task)

    # check if any players have been removed, disabled or hidden from Home
    # Assistant while we were disconnected, before forwarding the platforms,
    # as the server can still go away here.
    # never clean up dashboard devices: their registration is connection-scoped,
    # so the cache may still be empty right after a reconnect.
    try:
        all_player_configs = await mass.config.get_player_configs()
    except (MusicAssistantClientException, MusicAssistantError) as err:
        listen_task.cancel()
        await mass.disconnect()
        raise ConfigEntryNotReady(
            f"Lost connection to music assistant server {mass_url}: {err}"
        ) from err
    # the config summary carries no expose setting, so a player that is not
    # registered on the server keeps its device as long as its config is enabled
    player_ids = {
        config.player_id
        for config in all_player_configs
        if config.enabled
        and (
            (player := mass.players.get(config.player_id)) is None
            or player.expose_to_ha
        )
    }
    dev_reg = dr.async_get(hass)
    dev_entries = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    for device in dev_entries:
        for identifier in device.identifiers:
            if (
                identifier[0] == DOMAIN
                and not identifier[1].startswith(DASHBOARD_ID_PREFIX)
                and identifier[1] not in player_ids
            ):
                dev_reg.async_remove_device(device.id)

    # initialize platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # the user can disable the MCP server of Music Assistant
    if mass.get_provider("mcp_server"):
        if TYPE_CHECKING:
            assert mass.server_info is not None
        discovery_flow.async_create_flow(
            hass,
            "mcp",
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data=MCPServerDiscoveryInfo(
                domain=DOMAIN,
                name="Music Assistant",
                unique_id=mass.server_info.server_id,
                # the app announces the same URL, so the user gets one discovery
                url=f"{mass_url.rstrip('/')}/mcp",
                token=token,
                # Music Assistant applies the rights of the user itself
                requires_admin=False,
                forward_user_id=True,
            ),
        )

    def add_player(player: Player) -> None:
        """Handle adding Player from MA as HA device + entities."""
        entry.runtime_data.discovered_players.add(player.player_id)
        # run callback for each platform
        for handlers in entry.runtime_data.platform_handlers.values():
            handlers.add_player(player.player_id)

    def remove_player(player_id: str) -> None:
        """Handle removing Player from MA as HA device + entities."""
        if player_id in entry.runtime_data.discovered_players:
            entry.runtime_data.discovered_players.remove(player_id)
        for handlers in entry.runtime_data.platform_handlers.values():
            if handlers.remove_player is not None:
                handlers.remove_player(player_id)
        dev_reg = dr.async_get(hass)
        if hass_device := dev_reg.async_get_device_by_identifier(
            (DOMAIN, player_id), entry.entry_id
        ):
            dev_reg.async_remove_device(hass_device.id)

    # register listener for new players
    def handle_player_added(event: MassEvent) -> None:
        """Handle Mass Player Added event."""
        if TYPE_CHECKING:
            assert event.object_id is not None
        if event.object_id in entry.runtime_data.discovered_players:
            return
        player = mass.players.get(event.object_id)
        if TYPE_CHECKING:
            assert player is not None
        if not (player.enabled and player.expose_to_ha):
            return
        add_player(player)

    entry.async_on_unload(mass.subscribe(handle_player_added, EventType.PLAYER_ADDED))

    # add all current players
    for player in mass.players:
        if not (player.enabled and player.expose_to_ha):
            continue
        add_player(player)

    # register listener for removed players
    def handle_player_removed(event: MassEvent) -> None:
        """Handle Mass Player Removed event."""
        if event.object_id is None:
            return
        remove_player(event.object_id)

    entry.async_on_unload(
        mass.subscribe(handle_player_removed, EventType.PLAYER_REMOVED)
    )

    # register listener for player configs
    # (to handle toggling of the 'enabled' and 'expose_to_ha' settings)
    def handle_player_config_updated(event: MassEvent) -> None:
        """Handle Mass Player Config Updated event."""
        if event.object_id is None or not event.data:
            return
        player_id = event.object_id
        player_config = PlayerConfig.from_dict(event.data)
        exposed = player_config.enabled and player_config.get_value(
            ATTR_CONF_EXPOSE_PLAYER_TO_HA, True
        )
        if not exposed:
            # player is disabled or no longer exposed to Home Assistant;
            # also drops a device kept at setup for an unregistered player
            remove_player(player_id)
        elif exposed and player_id not in entry.runtime_data.discovered_players:
            # player is now enabled and exposed to Home Assistant
            if not (player := mass.players.get(player_id)):
                return  # guard
            add_player(player)

    entry.async_on_unload(
        mass.subscribe(handle_player_config_updated, EventType.PLAYER_CONFIG_UPDATED)
    )

    # register listener for player options
    def handle_player_options_updated(event: MassEvent) -> None:
        """Handle Mass Player Options Updated event."""
        if event.object_id not in entry.runtime_data.discovered_players:
            return
        for handlers in entry.runtime_data.platform_handlers.values():
            if handlers.update_player_options is not None:
                handlers.update_player_options(event.object_id)

    entry.async_on_unload(
        mass.subscribe(handle_player_options_updated, EventType.PLAYER_OPTIONS_UPDATED)
    )

    # The listen task skips its reload when it fails with an exception while
    # the entry is still being set up, so that case has to be caught here
    if listen_task.done() and (listen_error := listen_task.exception()) is not None:
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        try:
            await mass.disconnect()
        finally:
            raise ConfigEntryNotReady(listen_error) from listen_error


async def _client_listen(
    hass: HomeAssistant,
    entry: MusicAssistantConfigEntry,
    mass: MusicAssistantClient,
    init_ready: asyncio.Event,
) -> None:
    """Listen with the client."""
    try:
        await mass.start_listening(init_ready)
    except MusicAssistantError as err:
        if entry.state is not ConfigEntryState.LOADED:
            raise
        LOGGER.error("Failed to listen: %s", err)
    except Exception as err:  # pylint: disable=broad-except
        # We need to guard against unknown exceptions to not crash this task.
        if entry.state is not ConfigEntryState.LOADED:
            raise
        LOGGER.exception("Unexpected exception: %s", err)

    if not hass.is_stopping:
        LOGGER.debug("Disconnected from server. Reloading integration")
        hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))


async def async_unload_entry(
    hass: HomeAssistant, entry: MusicAssistantConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    mass_entry_data = entry.runtime_data
    mass_entry_data.listen_task.cancel()
    await mass_entry_data.mass.disconnect()


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: MusicAssistantConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # child devices cannot be removed on their own
        return False
    # the identifier is a player_id, or f"dashboard:{dashboard_id}" for displays
    identifier_value = next(
        (
            identifier[1]
            for identifier in device_entry.identifiers
            if identifier[0] == DOMAIN
        ),
        None,
    )
    if identifier_value is None:
        # this should not be possible at all, but guard it anyways
        return False
    mass = get_music_assistant_client(hass, config_entry.entry_id)
    if identifier_value.startswith(DASHBOARD_ID_PREFIX):
        dashboard_id = identifier_value.removeprefix(DASHBOARD_ID_PREFIX)
        # the display endpoint is still live, refuse removal
        return mass.dashboard.get(dashboard_id) is None
    if mass.players.get(identifier_value) is None:
        # player is already gone from the server, this is an orphaned device
        return True
    # try to remove the player from the server
    try:
        await mass.config.remove_player_config(identifier_value)
    except ActionUnavailable:
        return False
    else:
        return True
