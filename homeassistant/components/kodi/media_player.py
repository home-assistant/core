"""Support for interfacing with the XBMC/Kodi JSON-RPC API."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
import logging
import math
import re
from typing import Any, Concatenate, override

from jsonrpc_base.jsonrpc import ProtocolError, TransportError

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    async_process_play_media_url,
)
from homeassistant.const import ATTR_ENTITY_ID, CONF_DEVICE_ID, CONF_NAME, CONF_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.network import is_internal_request
from homeassistant.util import dt as dt_util

from .browse_media import (
    build_item_response,
    get_media_info,
    library_payload,
    media_source_content_filter,
)
from .connection import KodiConfigEntry, _error_text
from .const import DOMAIN, EVENT_TURN_OFF, EVENT_TURN_ON
from .entity import kodi_device_info

_LOGGER = logging.getLogger(__name__)

EVENT_KODI_CALL_METHOD_RESULT = "kodi_call_method_result"

# https://github.com/xbmc/xbmc/blob/master/xbmc/media/MediaType.h
MEDIA_TYPES = {
    "music": MediaType.MUSIC,
    "artist": MediaType.MUSIC,
    "album": MediaType.MUSIC,
    "song": MediaType.MUSIC,
    "video": MediaType.VIDEO,
    "set": MediaType.PLAYLIST,
    "musicvideo": MediaType.VIDEO,
    "movie": MediaType.MOVIE,
    "tvshow": MediaType.TVSHOW,
    "season": MediaType.TVSHOW,
    "episode": MediaType.TVSHOW,
    # Type 'channel' is used for radio or tv streams from pvr
    "channel": MediaType.CHANNEL,
    # Type 'audio' is used for audio media, that Kodi couldn't scroblle
    "audio": MediaType.MUSIC,
}


def _validation_error(key: str, **placeholders: str) -> ServiceValidationError:
    """Return a translated error for invalid input of an action."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _media_id(media_id: str | int) -> int:
    """Return the media ID of an action as a number."""
    try:
        return int(media_id)
    except ValueError as err:
        raise _validation_error("invalid_media_id", media_id=str(media_id)) from err


MAP_KODI_MEDIA_TYPES: dict[MediaType | str, str] = {
    MediaType.MOVIE: "movieid",
    MediaType.EPISODE: "episodeid",
}
VIDEO_PLAYLIST = 1
# Invalid params up to Kodi 21, not found since Kodi 22
KODI_UNKNOWN_ID_ERRORS = (-32602, -32098)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: KodiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Kodi media player platform."""
    name = config_entry.data[CONF_NAME] or config_entry.title
    if (uid := config_entry.unique_id) is None:
        uid = config_entry.entry_id

    entity = KodiEntity(config_entry.runtime_data, name, uid)
    async_add_entities([entity], update_before_add=True)


def _kodi_error(
    entity: KodiEntity,
    func: str,
    exc: Exception,
    error: type[HomeAssistantError] = HomeAssistantError,
) -> HomeAssistantError:
    """Return the translated error of a failed Kodi request."""
    _LOGGER.debug(
        "Running %s on %s failed: %s", func, entity.device_name, _error_text(exc)
    )
    if entity.state == MediaPlayerState.OFF:
        translation_key = "kodi_off"
    elif isinstance(exc, ProtocolError):
        translation_key = "kodi_error"
    else:
        translation_key = "communication_error"
    return error(
        translation_domain=DOMAIN,
        translation_key=translation_key,
        translation_placeholders={"name": entity.device_name},
    )


def cmd[_KodiEntityT: KodiEntity, **_P](
    func: Callable[Concatenate[_KodiEntityT, _P], Awaitable[Any]],
) -> Callable[Concatenate[_KodiEntityT, _P], Coroutine[Any, Any, None]]:
    """Raise a translated error when Kodi fails a command."""

    @wraps(func)
    async def wrapper(obj: _KodiEntityT, *args: _P.args, **kwargs: _P.kwargs) -> None:
        """Wrap all command methods."""
        try:
            await func(obj, *args, **kwargs)
        except (TransportError, ProtocolError) as exc:
            raise _kodi_error(obj, func.__name__, exc) from exc

    return wrapper


class KodiEntity(MediaPlayerEntity):
    """Representation of a XBMC/Kodi device."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "media_player"
    _attr_supported_features = (
        MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.SHUFFLE_SET
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
    )

    def __init__(self, manager, name, uid):
        """Initialize the Kodi entity."""
        self._manager = manager
        self._connection = manager.connection
        self._kodi = manager.kodi
        self._attr_unique_id = uid
        self._name = name
        self._device_id = None
        self._poll_failed = False
        self._state_generation = 0
        self._players = None
        self._properties = {}
        self._item = {}
        self._app_properties = {}
        self._media_position_updated_at = None
        self._media_position = None
        # Asks a running refresh to read Kodi once more
        self._refresh_requested = False
        # Actions run in parallel, and two of them must not mix on a playlist
        self._playlist_lock = asyncio.Lock()

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device with the version Kodi reported so far."""
        return kodi_device_info(self._manager.entry)

    @property
    def device_name(self) -> str:
        """Return the name of the device as the user sees it."""
        if (device := self.device_entry) is None:
            return self._name
        return device.name_by_user or self._name

    def _reset_state(self, players=None):
        self._state_generation += 1
        self._players = players
        self._properties = {}
        self._item = {}
        self._app_properties = {}
        self._media_position_updated_at = None
        self._media_position = None

    @property
    def _kodi_is_off(self):
        return self._players is None

    @property
    def _no_active_players(self):
        return not self._players

    @callback
    def async_on_speed_event(self, sender, data):
        """Handle player changes between playing and paused."""
        self._properties["speed"] = data["player"]["speed"]
        self._async_request_refresh()

    @callback
    def async_on_stop(self, sender, data):
        """Handle the stop of the player playback."""
        # Prevent stop notifications which are sent after quit notification
        if self._manager.version is None and self._kodi_is_off:
            return

        # A refresh asked for before the stop could undo what Kodi reports after it
        self._refresh_requested = False
        self._reset_state([])
        self.async_write_ha_state()

    @callback
    def async_on_volume_changed(self, sender, data):
        """Handle the volume changes."""
        self._app_properties["volume"] = data["volume"]
        self._app_properties["muted"] = data["muted"]
        self.async_write_ha_state()

    @callback
    def async_on_key_press(self, sender, data):
        """Handle a incoming key press notification."""
        self.hass.bus.async_fire(
            f"{DOMAIN}_keypress",
            {
                CONF_TYPE: "keypress",
                CONF_DEVICE_ID: self._device_id,
                ATTR_ENTITY_ID: self.entity_id,
                "sender": sender,
                "data": data,
            },
        )

    @property
    @override
    def state(self) -> MediaPlayerState:
        """Return the state of the device."""
        if self._kodi_is_off:
            return MediaPlayerState.OFF

        if self._no_active_players:
            return MediaPlayerState.IDLE

        if self._properties.get("speed") == 0:
            return MediaPlayerState.PAUSED

        return MediaPlayerState.PLAYING

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the notifications of Kodi."""
        if self.device_entry:
            self._device_id = self.device_entry.id
        if not self._connection.can_subscribe:
            return

        for notification, handler in (
            ("Player.OnPause", self.async_on_speed_event),
            ("Player.OnPlay", self.async_on_speed_event),
            ("Player.OnAVStart", self.async_on_speed_event),
            ("Player.OnAVChange", self.async_on_speed_event),
            ("Player.OnResume", self.async_on_speed_event),
            ("Player.OnSpeedChanged", self.async_on_speed_event),
            ("Player.OnSeek", self.async_on_speed_event),
            ("Player.OnStop", self.async_on_stop),
            ("Application.OnVolumeChanged", self.async_on_volume_changed),
            ("Other.OnKeyPress", self.async_on_key_press),
        ):
            self.async_on_remove(self._connection.subscribe(notification, handler))
        self.async_on_remove(
            self._manager.async_add_listener(self._async_connection_changed)
        )

        # Kodi can change between the first update and the subscriptions
        self._async_connection_changed()

    @callback
    def _async_connection_changed(self) -> None:
        """Refresh the state after a connect, reset it when Kodi is gone."""
        if self._manager.version is None:
            self._reset_state()
            self.async_write_ha_state()
            return

        self._async_update_device()
        self._async_request_refresh()

    @callback
    def _async_update_device(self) -> None:
        """Store the Kodi version on the device."""
        if self.device_entry and self._manager.version is not None:
            dr.async_get(self.hass).async_update_device(
                self.device_entry.id, sw_version=self._manager.version
            )

    @callback
    def _async_request_refresh(self) -> None:
        """Refresh the state, or once more when a refresh runs now."""
        self._refresh_requested = True
        self.async_schedule_update_ha_state(True)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Drop a refresh requested or running when the entity is removed."""
        self._refresh_requested = False
        self._state_generation += 1

    async def async_update(self) -> None:
        """Retrieve latest state."""
        # Home Assistant drops an update requested while this one runs
        self._refresh_requested = True
        while self._refresh_requested:
            self._refresh_requested = False
            try:
                await self._async_update_state()
            except (TransportError, ProtocolError) as error:
                if not self._connection.can_subscribe:
                    self._poll_failed = True
                # If Kodi is off, we expect calls to fail
                log_function = (
                    _LOGGER.debug
                    if self.state == MediaPlayerState.OFF
                    else _LOGGER.error
                )
                log_function(
                    "Error refreshing %s: %s", self.device_name, _error_text(error)
                )

    async def _async_update_state(self) -> None:
        """Retrieve the state of Kodi and of the playing item."""
        if not self._connection.connected:
            self._reset_state()
            return

        # A notification or the watchdog can reset the state while a request
        # is pending.
        # The replies of a refresh that started before the reset are dropped.
        generation = self._state_generation

        try:
            players = await self._kodi.get_players()
        except TransportError, ProtocolError:
            if not self._connection.can_subscribe:
                self._poll_failed = True
                self._reset_state()
                return
            raise

        if generation != self._state_generation:
            return

        # Over HTTP Kodi could be updated during an outage
        if not self._connection.can_subscribe and (
            self._poll_failed or self._manager.version is None
        ):
            try:
                await self._manager.async_read_version()
            except TransportError, ProtocolError:
                # The next poll asks again
                if generation != self._state_generation:
                    return
            else:
                if generation != self._state_generation:
                    return
                self._poll_failed = False
                self._async_update_device()

        if not players:
            self._reset_state(players)
            return

        self._players = players

        app_properties = await self._kodi.get_application_properties(
            ["volume", "muted"]
        )
        if generation != self._state_generation:
            return
        self._app_properties = app_properties

        properties = await self._kodi.get_player_properties(
            players[0], ["time", "totaltime", "speed", "live"]
        )
        if generation != self._state_generation:
            return
        self._properties = properties

        position = properties["time"]
        if self._media_position != position:
            self._media_position_updated_at = dt_util.utcnow()
            self._media_position = position

        item = await self._kodi.get_playing_item_properties(
            players[0],
            [
                "title",
                "file",
                "uniqueid",
                "thumbnail",
                "artist",
                "albumartist",
                "showtitle",
                "album",
                "season",
                "episode",
                "streamdetails",
            ],
        )
        if generation == self._state_generation:
            self._item = item

    @property
    @override
    def should_poll(self) -> bool:
        """Return True if entity has to be polled for state."""
        return not self._connection.can_subscribe

    @property
    @override
    def volume_level(self) -> float | None:
        """Volume level of the media player (0..1)."""
        if "volume" in self._app_properties:
            return int(self._app_properties["volume"]) / 100.0
        return None

    @property
    @override
    def is_volume_muted(self):
        """Boolean if volume is currently muted."""
        return self._app_properties.get("muted")

    @property
    @override
    def media_content_id(self):
        """Content ID of current playing media."""
        return self._item.get("uniqueid", None)

    @property
    @override
    def media_content_type(self):
        """Content type of current playing media.

        If the media type cannot be detected, the player type is used.
        """
        item_type = MEDIA_TYPES.get(self._item.get("type"))
        if (item_type is None or item_type == "channel") and self._players:
            return MEDIA_TYPES.get(self._players[0]["type"])
        return item_type

    @property
    @override
    def media_duration(self):
        """Duration of current playing media in seconds."""
        if self._properties.get("live"):
            return None

        if (total_time := self._properties.get("totaltime")) is None:
            return None

        return (
            total_time["hours"] * 3600
            + total_time["minutes"] * 60
            + total_time["seconds"]
        )

    @property
    @override
    def media_position(self):
        """Position of current playing media in seconds."""
        if (time := self._properties.get("time")) is None:
            return None

        return time["hours"] * 3600 + time["minutes"] * 60 + time["seconds"]

    @property
    @override
    def media_position_updated_at(self):
        """Last valid time of media position."""
        return self._media_position_updated_at

    @property
    @override
    def media_image_url(self):
        """Image url of current playing media."""
        if (thumbnail := self._item.get("thumbnail")) is None:
            return None

        return self._kodi.thumbnail_url(thumbnail)

    @property
    @override
    def media_title(self):
        """Title of current playing media."""
        # find a string we can use as a title
        item = self._item
        return item.get("title") or item.get("label") or item.get("file")

    @property
    @override
    def media_series_title(self):
        """Title of series of current playing media, TV show only."""
        # Kodi reports an empty string when the item has none
        return self._item.get("showtitle") or None

    @property
    @override
    def media_season(self):
        """Season of current playing media, TV show only."""
        # Kodi reports a negative number (-1) when the item has none
        if (season := self._item.get("season", -1)) < 0:
            return None
        return season

    @property
    @override
    def media_episode(self):
        """Episode of current playing media, TV show only."""
        # Kodi reports a negative number (-1) when the item has none
        if (episode := self._item.get("episode", -1)) < 0:
            return None
        return episode

    @property
    @override
    def media_album_name(self):
        """Album name of current playing media, music track only."""
        # Kodi reports an empty string when the item has none
        return self._item.get("album") or None

    @property
    @override
    def media_artist(self):
        """Artist of current playing media, music track only."""
        if artists := self._item.get("artist"):
            return artists[0]

        return None

    @property
    @override
    def media_album_artist(self):
        """Album artist of current playing media, music track only."""
        if artists := self._item.get("albumartist"):
            return artists[0]

        return None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the state attributes."""
        state_attr: dict[str, str | None] = {}
        if self.state == MediaPlayerState.OFF:
            return state_attr

        state_attr["dynamic_range"] = "sdr"
        if (video_details := self._item.get("streamdetails", {}).get("video")) and (
            hdr_type := video_details[0].get("hdrtype")
        ):
            state_attr["dynamic_range"] = hdr_type

        return state_attr

    @override
    async def async_turn_on(self) -> None:
        """Turn the media player on."""
        _LOGGER.debug("Firing event to turn on device")
        self.hass.bus.async_fire(EVENT_TURN_ON, {ATTR_ENTITY_ID: self.entity_id})

    @override
    async def async_turn_off(self) -> None:
        """Turn the media player off."""
        _LOGGER.debug("Firing event to turn off device")
        self.hass.bus.async_fire(EVENT_TURN_OFF, {ATTR_ENTITY_ID: self.entity_id})

    @cmd
    @override
    async def async_volume_up(self) -> None:
        """Volume up the media player."""
        await self._kodi.volume_up()

    @cmd
    @override
    async def async_volume_down(self) -> None:
        """Volume down the media player."""
        await self._kodi.volume_down()

    @cmd
    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level, range 0..1."""
        await self._kodi.set_volume_level(int(volume * 100))

    @cmd
    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Mute (true) or unmute (false) media player."""
        await self._kodi.mute(mute)

    @cmd
    @override
    async def async_media_play_pause(self) -> None:
        """Pause media on media player."""
        await self._kodi.play_pause()

    @cmd
    @override
    async def async_media_play(self) -> None:
        """Play media."""
        await self._kodi.play()

    @cmd
    @override
    async def async_media_pause(self) -> None:
        """Pause the media player."""
        await self._kodi.pause()

    @cmd
    @override
    async def async_media_stop(self) -> None:
        """Stop the media player."""
        await self._kodi.stop()

    @cmd
    @override
    async def async_media_next_track(self) -> None:
        """Send next track command."""
        await self._kodi.next_track()

    @cmd
    @override
    async def async_media_previous_track(self) -> None:
        """Send next track command."""
        await self._kodi.previous_track()

    @cmd
    @override
    async def async_media_seek(self, position: float) -> None:
        """Send seek command."""
        # The schema of media_seek lets an infinite or too large position through
        if not math.isfinite(position * 1000):
            raise _validation_error("invalid_seek_position", position=str(position))
        if not await self._kodi.media_seek(position):
            raise _validation_error("no_active_player_seek", name=self.device_name)

    @cmd
    @override
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Send the play_media command to the media player."""
        if media_source.is_media_source_id(media_id):
            media_type = MediaType.URL
            play_item = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id = play_item.url

        # Kodi starts nearly everything through a playlist it clears first
        async with self._playlist_lock:
            await self._async_play(media_type, media_id)

    async def _async_play(self, media_type: str, media_id: str) -> None:
        """Start the media on Kodi."""
        media_type_lower = media_type.lower()

        if media_type_lower == MediaType.CHANNEL:
            await self._kodi.play_channel(_media_id(media_id))
        elif media_type_lower == MediaType.PLAYLIST:
            await self._kodi.play_playlist(_media_id(media_id))
        elif media_type_lower == "file":
            await self._kodi.play_file(media_id)
        elif media_type_lower == "directory":
            await self._kodi.play_directory(media_id)
        elif media_type_lower in [
            MediaType.ARTIST,
            MediaType.ALBUM,
            MediaType.TRACK,
        ]:
            library_id = _media_id(media_id)
            await self.async_clear_playlist()
            await self.async_add_to_playlist(media_type_lower, library_id)
            await self._kodi.play_playlist(0)
        elif media_type_lower in [MediaType.MOVIE, MediaType.EPISODE]:
            await self._kodi.play_item(
                {MAP_KODI_MEDIA_TYPES[media_type_lower]: _media_id(media_id)}
            )
        elif media_type_lower in [MediaType.SEASON, MediaType.TVSHOW]:
            await self._async_play_episodes(media_type_lower, media_id)
        else:
            media_id = async_process_play_media_url(self.hass, media_id)

            await self._kodi.play_file(media_id)

    async def _async_play_episodes(self, media_type: str, media_id: str) -> None:
        """Play the episodes of a TV show or a season from the video playlist."""
        season: int | None = None
        if media_type == MediaType.TVSHOW:
            tv_show_id = _media_id(media_id)
        elif "/" in media_id:
            tv_show_text, season_text = media_id.split("/", 1)
            if not (tv_show_text.isdecimal() and season_text.isdecimal()):
                raise _validation_error("invalid_season_id", media_id=media_id)
            tv_show_id = int(tv_show_text)
            season = int(season_text)
        else:
            season_id = _media_id(media_id)
            try:
                details = await self._kodi.get_season_details(
                    season_id, ["tvshowid", "season"]
                )
            except ProtocolError as err:
                if not err.args or err.args[0] not in KODI_UNKNOWN_ID_ERRORS:
                    raise
                raise _validation_error("invalid_season_id", media_id=media_id) from err
            tv_show_id = details["seasondetails"]["tvshowid"]
            season = details["seasondetails"]["season"]

        episodes: list[dict[str, Any]] = []
        # For a TV show ID of 0 Kodi returns the episodes of every TV show
        if tv_show_id > 0:
            # Kodi sorts the specials of a season to where they were aired
            params: dict[str, Any] = {
                "tvshowid": tv_show_id,
                "properties": ["season"],
                "sort": {"method": "episode"},
            }
            if season is not None:
                params["season"] = season
            result = await self._kodi.call_method("VideoLibrary.GetEpisodes", **params)
            episodes = [
                episode
                for episode in result.get("episodes", [])
                # A TV show plays without its specials (season 0)
                if season is not None or episode["season"] > 0
            ]
        if not episodes:
            raise _validation_error(
                "no_episodes", name=self.device_name, media_id=media_id
            )

        await self._kodi.clear_playlist(VIDEO_PLAYLIST)
        await self._kodi.add_to_playlist(
            VIDEO_PLAYLIST,
            [{"episodeid": episode["episodeid"]} for episode in episodes],
        )
        await self._kodi.play_playlist(VIDEO_PLAYLIST)

    @cmd
    @override
    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Set shuffle mode, for the first player."""
        if not await self._kodi.set_shuffle(shuffle):
            raise _validation_error("no_active_player", name=self.device_name)

    async def async_call_method(self, method, **kwargs):
        """Run Kodi JSONRPC API method with params."""
        _LOGGER.debug("Run API method %s, kwargs=%s", method, kwargs)
        result_ok = False
        try:
            result = await self._kodi.call_method(method, **kwargs)
            result_ok = True
        except ProtocolError as exc:
            result = exc.args[2]["error"]
            _LOGGER.error(
                "Run API method %s.%s(%s) error: %s",
                self.entity_id,
                method,
                kwargs,
                result,
            )
        except TransportError:
            result = None
            _LOGGER.warning(
                "TransportError trying to run API method %s.%s(%s)",
                self.entity_id,
                method,
                kwargs,
            )

        if isinstance(result, dict):
            event_data = {
                "entity_id": self.entity_id,
                "result": result,
                "result_ok": result_ok,
                "input": {"method": method, "params": kwargs},
            }
            _LOGGER.debug("EVENT kodi_call_method_result: %s", event_data)
            self.hass.bus.async_fire(
                EVENT_KODI_CALL_METHOD_RESULT, event_data=event_data
            )
        return result

    @override
    async def async_clear_playlist(self) -> None:
        """Clear default playlist (i.e. playlistid=0)."""
        await self._kodi.clear_playlist()

    async def async_add_to_playlist(self, media_type, media_id):
        """Add media item to default playlist (i.e. playlistid=0)."""
        if media_type == MediaType.ARTIST:
            await self._kodi.add_artist_to_playlist(int(media_id))
        elif media_type == MediaType.ALBUM:
            await self._kodi.add_album_to_playlist(int(media_id))
        elif media_type == MediaType.TRACK:
            await self._kodi.add_song_to_playlist(int(media_id))

    @cmd
    async def async_add_media_to_playlist(
        self,
        media_type: str,
        media_id: str | int | None = None,
        media_name: str | None = None,
        artist_name: str = "",
    ) -> None:
        """Add a media to default playlist.

        First the media type must be selected, then
        the media can be specified in terms of id or
        name and optionally artist name.
        All the albums of an artist can be added with
        media_name="ALL"
        """
        if media_type == "SONG":
            if media_id is None:
                if not media_name:
                    raise _validation_error("missing_media")
                media_id = await self._async_find_song(media_name, artist_name)
            await self._kodi.add_song_to_playlist(_media_id(media_id))

        elif media_type == "ALBUM":
            if media_id is None:
                if media_name is None or media_name == "ALL":
                    await self._async_add_all_albums(artist_name)
                    return
                if not media_name:
                    raise _validation_error("missing_media")

                media_id = await self._async_find_album(media_name, artist_name)
            await self._kodi.add_album_to_playlist(_media_id(media_id))

        else:
            raise _validation_error("invalid_media_type", media_type=media_type)

    async def _async_add_all_albums(self, artist_name: str) -> None:
        """Add all albums of an artist to default playlist (i.e. playlistid=0).

        The artist is specified in terms of name.
        """
        if not artist_name:
            raise _validation_error("missing_artist_name")
        artist_id = await self._async_find_artist(artist_name)

        albums = await self._kodi.get_albums(artist_id)
        # Kodi leaves out the list when nothing matches
        if not albums.get("albums"):
            raise _validation_error("no_albums", artist_name=artist_name)

        for alb in albums["albums"]:
            await self._kodi.add_album_to_playlist(int(alb["albumid"]))

    async def _async_find_artist(self, artist_name: str) -> int:
        """Find artist by name."""
        artists = (await self._kodi.get_artists()).get("artists", [])
        index = self._find(artist_name, [a["artist"] for a in artists])
        if index is None:
            raise _validation_error("artist_not_found", artist_name=artist_name)
        artist_id: int = artists[index]["artistid"]
        return artist_id

    async def _async_find_song(self, song_name: str, artist_name: str = "") -> int:
        """Find song by name and optionally artist name."""
        artist_id = None
        if artist_name:
            artist_id = await self._async_find_artist(artist_name)

        songs = (await self._kodi.get_songs(artist_id)).get("songs", [])
        index = self._find(song_name, [a["label"] for a in songs])
        if index is None:
            raise _validation_error("song_not_found", media_name=song_name)
        song_id: int = songs[index]["songid"]
        return song_id

    async def _async_find_album(self, album_name: str, artist_name: str = "") -> int:
        """Find album by name and optionally artist name."""
        artist_id = None
        if artist_name:
            artist_id = await self._async_find_artist(artist_name)

        albums = (await self._kodi.get_albums(artist_id)).get("albums", [])
        index = self._find(album_name, [a["label"] for a in albums])
        if index is None:
            raise _validation_error("album_not_found", media_name=album_name)
        album_id: int = albums[index]["albumid"]
        return album_id

    @staticmethod
    def _find(key_word: str, words: list[str]) -> int | None:
        """Return the index of the first exact match or the best word match."""
        if not key_word.strip(" "):
            return None
        exact = re.compile(re.escape(key_word), re.IGNORECASE)
        for index, word in enumerate(words):
            if exact.fullmatch(word):
                return index
        patterns = [
            re.compile(f"(^| ){re.escape(key)}( |$)", re.IGNORECASE)
            for key in key_word.split(" ")
            if key
        ]
        best_index = None
        best_rate = 0
        for index, word in enumerate(words):
            rate = sum(pattern.search(word) is not None for pattern in patterns)
            if rate > best_rate:
                best_index = index
                best_rate = rate
        return best_index

    @override
    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Implement the websocket media browsing helper."""
        is_internal = is_internal_request(self.hass)

        async def _get_thumbnail_url(
            media_content_type,
            media_content_id,
            media_image_id=None,
            thumbnail_url=None,
        ):
            if is_internal:
                return self._kodi.thumbnail_url(thumbnail_url)

            return self.get_browse_image_url(
                media_content_type,
                media_content_id,
                media_image_id,
            )

        if media_content_type in [None, "library"]:
            return await library_payload(self.hass)

        if media_content_id and media_source.is_media_source_id(media_content_id):
            return await media_source.async_browse_media(
                self.hass, media_content_id, content_filter=media_source_content_filter
            )

        search_id = media_content_id or ""
        payload = {
            "search_type": media_content_type,
            "search_id": search_id,
        }

        try:
            response = await build_item_response(
                self._kodi, payload, _get_thumbnail_url
            )
        except (TransportError, ProtocolError) as exc:
            raise _kodi_error(self, "async_browse_media", exc, BrowseError) from exc
        if response is None:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="media_not_found",
                translation_placeholders={
                    "media_content_type": str(media_content_type),
                    "media_content_id": search_id,
                },
            )
        return response

    @override
    async def async_get_browse_image(
        self,
        media_content_type: MediaType | str,
        media_content_id: str,
        media_image_id: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """Get media image from kodi server."""
        try:
            image_url, _, _ = await get_media_info(
                self._kodi, media_content_id, media_content_type
            )
        except ProtocolError, TransportError:
            return (None, None)

        if image_url:
            return await self._async_fetch_image(image_url)

        return (None, None)
