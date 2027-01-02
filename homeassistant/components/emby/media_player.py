"""Support to interface with the Emby API."""

from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime
from functools import wraps
import logging
from typing import TYPE_CHECKING, Any, Concatenate, override

import probatio
from pyemby import (
    EmbyAuthError,
    EmbyConnectionError,
    EmbyDevice as PyEmbyDevice,
    EmbyError,
    EmbyServer,
)

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    PLATFORM_SCHEMA as MEDIA_PLAYER_PLATFORM_SCHEMA,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    DEVICE_DEFAULT_NAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from . import EmbyConfigEntry
from .const import DEFAULT_SSL, DOMAIN
from .issue import async_create_deprecated_yaml_issue, async_create_import_failed_issue

_LOGGER = logging.getLogger(__name__)

MEDIA_TYPE_TRAILER = "trailer"

DEFAULT_HOST = "localhost"

SUPPORT_EMBY = (
    MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.PLAY
)

PLATFORM_SCHEMA = MEDIA_PLAYER_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): cv.string,
        probatio.Optional(CONF_HOST, default=DEFAULT_HOST): cv.string,
        probatio.Optional(CONF_PORT): probatio.Port(),
        probatio.Optional(CONF_SSL, default=DEFAULT_SSL): cv.boolean,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    _: AddEntitiesCallback,
    _discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Migrate the YAML media player platform configuration to a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(config)
    )
    if (
        result["type"] is FlowResultType.ABORT
        and result["reason"] != "already_configured"
    ):
        async_create_import_failed_issue(hass, result["reason"], config)
    else:
        async_create_deprecated_yaml_issue(hass)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EmbyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Emby media players."""
    emby = entry.runtime_data
    server_id = entry.unique_id
    if TYPE_CHECKING:
        assert server_id is not None
    entity_registry = er.async_get(hass)
    server_device_id = dr.async_get_device_id_by_identifier(
        hass, (DOMAIN, server_id), config_entry_id=entry.entry_id
    )

    emby_devices: set[str] = set()

    @callback
    def device_update_callback(data: int) -> None:
        """Handle devices which are added to Emby."""
        new_devices = []
        for dev_id in emby.devices:
            if dev_id not in emby_devices:
                emby_devices.add(dev_id)
                _async_migrate_unique_id(entity_registry, entry, server_id, dev_id)
                new_devices.append(
                    EmbyDevice(emby, server_id, server_device_id, dev_id)
                )

        if new_devices:
            _LOGGER.debug("Adding new devices: %s", new_devices)
            async_add_entities(new_devices, True)

    emby.add_new_devices_callback(device_update_callback)


@callback
def _async_migrate_unique_id(
    entity_registry: er.EntityRegistry,
    entry: EmbyConfigEntry,
    server_id: str,
    device_id: str,
) -> None:
    """Move a media player from the YAML platform's unique ID to this server's."""
    # The YAML platform used the client key alone, which is not unique across servers
    if not (
        entity_id := entity_registry.async_get_entity_id(
            MEDIA_PLAYER_DOMAIN, DOMAIN, device_id
        )
    ):
        return
    entity_entry = entity_registry.async_get(entity_id)
    if TYPE_CHECKING:
        assert entity_entry is not None
    if entity_entry.config_entry_id not in (None, entry.entry_id):
        return
    new_unique_id = f"{server_id}_{device_id}"
    # A downgrade and upgrade can leave a media player with each unique ID
    if entity_registry.async_get_entity_id(MEDIA_PLAYER_DOMAIN, DOMAIN, new_unique_id):
        return
    entity_registry.async_update_entity(
        entity_id, config_entry_id=entry.entry_id, new_unique_id=new_unique_id
    )


def emby_command[_EmbyDeviceT: EmbyDevice, **_P](
    func: Callable[Concatenate[_EmbyDeviceT, _P], Awaitable[None]],
) -> Callable[Concatenate[_EmbyDeviceT, _P], Coroutine[Any, Any, None]]:
    """Raise HomeAssistantError when an Emby command fails."""

    @wraps(func)
    async def wrapper(self: _EmbyDeviceT, *args: _P.args, **kwargs: _P.kwargs) -> None:
        try:
            await func(self, *args, **kwargs)
        except EmbyAuthError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except EmbyConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except EmbyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from err

    return wrapper


class EmbyDevice(MediaPlayerEntity):
    """Representation of an Emby device."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False

    def __init__(
        self,
        emby: EmbyServer,
        server_id: str,
        server_device_id: str,
        device_id: str,
    ) -> None:
        """Initialize the Emby device."""
        _LOGGER.debug("New Emby Device initialized with ID: %s", device_id)
        self.emby = emby
        self.device_id = device_id
        self.device: PyEmbyDevice = self.emby.devices[self.device_id]

        self.media_status_last_position: float | None = None
        self.media_status_received: datetime | None = None

        self._attr_unique_id = f"{server_id}_{device_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            manufacturer="Emby",
            model=self.device.client,
            name=self.device.name or DEVICE_DEFAULT_NAME,
            sw_version=self.device.app_version,
            via_device_id=server_device_id,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        self.emby.add_update_callback(self.async_update_callback, self.device_id)
        self.async_on_remove(
            lambda: self.emby.remove_update_callback(
                self.async_update_callback, self.device_id
            )
        )
        self.emby.add_connection_callback(self.async_connection_callback)
        self.async_on_remove(
            lambda: self.emby.remove_connection_callback(self.async_connection_callback)
        )

    @callback
    def async_connection_callback(self, connected: bool) -> None:
        """Handle the server connection being made or lost."""
        self.async_write_ha_state()

    @callback
    def async_update_callback(self, msg: str) -> None:
        """Handle device updates."""
        # Check if we should update progress
        if position := self.device.media_position:
            if position != self.media_status_last_position:
                self.media_status_last_position = position
                self.media_status_received = dt_util.utcnow()
        elif not self.device.is_nowplaying:
            # No position, but we have an old value and are still playing
            self.media_status_last_position = None
            self.media_status_received = None

        if self.device_entry:
            dr.async_get(self.hass).async_update_device(
                self.device_entry.id,
                name=self.device.name or DEVICE_DEFAULT_NAME,
                sw_version=self.device.app_version,
            )

        self.async_write_ha_state()

    @property
    @override
    def available(self) -> bool:
        """Return if the server connection is live and the session is active."""
        return self.emby.connected and self.device.is_active

    @property
    def supports_remote_control(self) -> bool:
        """Return control ability."""
        return self.device.supports_remote_control

    @property
    @override
    def state(self) -> MediaPlayerState | None:
        """Return the state of the device."""
        state = self.device.state
        if state == "Paused":
            return MediaPlayerState.PAUSED
        if state == "Playing":
            return MediaPlayerState.PLAYING
        if state == "Idle":
            return MediaPlayerState.IDLE
        if state == "Off":
            return MediaPlayerState.OFF
        return None

    @property
    @override
    def app_name(self) -> str | None:
        """Return current user as app_name."""
        # Ideally the media_player object would have a user property.
        return self.device.username

    @property
    @override
    def media_content_id(self) -> str | None:
        """Content ID of current playing media."""
        return self.device.media_id

    @property
    @override
    def media_content_type(self) -> MediaType | str | None:
        """Content type of current playing media."""
        media_type = self.device.media_type
        if media_type == "Episode":
            return MediaType.TVSHOW
        if media_type == "Movie":
            return MediaType.MOVIE
        if media_type == "Trailer":
            return MEDIA_TYPE_TRAILER
        if media_type == "Music":
            return MediaType.MUSIC
        if media_type == "Video":
            return MediaType.VIDEO
        if media_type == "Audio":
            return MediaType.MUSIC
        if media_type == "TvChannel":
            return MediaType.CHANNEL
        return None

    @property
    @override
    def media_duration(self) -> int | None:
        """Return the duration of current playing media in seconds."""
        if (runtime := self.device.media_runtime) is None:
            return None
        return int(runtime)

    @property
    @override
    def media_position(self) -> int | None:
        """Return the position of current playing media in seconds."""
        if (position := self.media_status_last_position) is None:
            return None
        return int(position)

    @property
    @override
    def media_position_updated_at(self) -> datetime | None:
        """When was the position of the current playing media valid.

        Returns value from homeassistant.util.dt.utcnow().
        """
        return self.media_status_received

    @property
    @override
    def media_image_url(self) -> str | None:
        """Return the image URL of current playing media."""
        return self.device.media_image_url

    @property
    @override
    def media_title(self) -> str | None:
        """Return the title of current playing media."""
        return self.device.media_title

    @property
    @override
    def media_season(self) -> str | None:
        """Season of current playing media (TV Show only)."""
        if (season := self.device.media_season) is None:
            return None
        return str(season)

    @property
    @override
    def media_series_title(self) -> str | None:
        """Return the title of the series of current playing media (TV)."""
        return self.device.media_series_title

    @property
    @override
    def media_episode(self) -> str | None:
        """Return the episode of current playing media (TV only)."""
        if (episode := self.device.media_episode) is None:
            return None
        return str(episode)

    @property
    @override
    def media_album_name(self) -> str | None:
        """Return the album name of current playing media (Music only)."""
        return self.device.media_album_name

    @property
    @override
    def media_artist(self) -> str | None:
        """Return the artist of current playing media (Music track only)."""
        return self.device.media_artist

    @property
    @override
    def media_album_artist(self) -> str | None:
        """Return the album artist of current playing media (Music only)."""
        return self.device.media_album_artist

    @property
    @override
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Flag media player features that are supported."""
        if self.supports_remote_control:
            return SUPPORT_EMBY
        return MediaPlayerEntityFeature(0)

    @override
    @emby_command
    async def async_media_play(self) -> None:
        """Play media."""
        await self.device.media_play()

    @override
    @emby_command
    async def async_media_pause(self) -> None:
        """Pause the media player."""
        await self.device.media_pause()

    @override
    @emby_command
    async def async_media_stop(self) -> None:
        """Stop the media player."""
        await self.device.media_stop()

    @override
    @emby_command
    async def async_media_next_track(self) -> None:
        """Send next track command."""
        await self.device.media_next()

    @override
    @emby_command
    async def async_media_previous_track(self) -> None:
        """Send next track command."""
        await self.device.media_previous()

    @override
    @emby_command
    async def async_media_seek(self, position: float) -> None:
        """Send seek command."""
        await self.device.media_seek(position)
