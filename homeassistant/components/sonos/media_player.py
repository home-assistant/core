"""Support to interface with Sonos players."""

import datetime as dt
from functools import partial
import logging
import os
from typing import TYPE_CHECKING, Any, override
from urllib.parse import quote, urlparse

from soco import SoCo
from soco.core import (
    MUSIC_SRC_LIBRARY,
    MUSIC_SRC_LINE_IN,
    MUSIC_SRC_RADIO,
    PLAY_MODE_BY_MEANING,
    PLAY_MODES,
)
from soco.data_structures import DidlFavorite, DidlMusicTrack, DidlObject
from soco.exceptions import SoCoException
from sonos_websocket import CLIP_ID_KEY
from sonos_websocket.exception import SonosWebsocketError

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
    RepeatMode,
    SearchMedia,
    SearchMediaQuery,
    async_process_play_media_url,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import media_browser
from .const import (
    ATTR_QUEUE_POSITION,
    DOMAIN,
    LONG_SERVICE_TIMEOUT,
    MEDIA_TYPE_DIRECTORY,
    MEDIA_TYPES_TO_SONOS,
    MODELS_LINEIN_AND_TV,
    MODELS_LINEIN_ONLY,
    MODELS_TV_ONLY,
    PLAYABLE_MEDIA_TYPES,
    PLEX_URI_SCHEME,
    SONOS_CREATE_MEDIA_PLAYER,
    SONOS_FAVORITES_UPDATED,
    SONOS_MEDIA_UPDATED,
    SONOS_STATE_PLAYING,
    SONOS_STATE_TRANSITIONING,
    SOURCE_LINEIN,
    SOURCE_TV,
)
from .entity import SonosEntity
from .helpers import UnjoinData, soco_error
from .media import SonosMedia
from .speaker import SonosSpeaker

if TYPE_CHECKING:
    from .helpers import SonosConfigEntry

_LOGGER = logging.getLogger(__name__)

ANNOUNCEMENT_TIMEOUT = 120
UNJOIN_SERVICE_TIMEOUT = 0.1
VOLUME_INCREMENT = 2

REPEAT_TO_SONOS = {
    RepeatMode.OFF: False,
    RepeatMode.ALL: True,
    RepeatMode.ONE: "ONE",
}

SONOS_TO_REPEAT = {meaning: mode for mode, meaning in REPEAT_TO_SONOS.items()}

UPNP_ERRORS_TO_IGNORE = ["701", "711", "712"]
ANNOUNCE_NOT_SUPPORTED_ERRORS: list[str] = ["globalError"]
ANNOUNCE_AUDIOCLIP_SUPPORTED_FORMATS: frozenset[str] = frozenset({".mp3", ".wav"})


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: SonosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Sonos from a config entry."""

    @callback
    def async_create_entities(speaker: SonosSpeaker) -> None:
        """Handle device discovery and create entities."""
        _LOGGER.debug("Creating media_player on %s", speaker.zone_name)
        async_add_entities([SonosMediaPlayerEntity(speaker, config_entry)])

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SONOS_CREATE_MEDIA_PLAYER, async_create_entities)
    )


class SonosMediaPlayerEntity(SonosEntity, MediaPlayerEntity):
    """Representation of a Sonos entity."""

    _attr_name = None
    _attr_supported_features = (
        MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.CLEAR_PLAYLIST
        | MediaPlayerEntityFeature.GROUPING
        | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
        | MediaPlayerEntityFeature.MEDIA_ENQUEUE
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.REPEAT_SET
        | MediaPlayerEntityFeature.SEARCH_MEDIA
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.SHUFFLE_SET
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
    )
    _attr_media_content_type = MediaType.MUSIC
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER

    def __init__(self, speaker: SonosSpeaker, config_entry: SonosConfigEntry) -> None:
        """Initialize the media player entity."""
        super().__init__(speaker, config_entry)
        self._attr_unique_id = self.soco.uid

    @property
    @override
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Flag media player features that are supported."""
        features = self._attr_supported_features
        if self.source_list:
            features |= MediaPlayerEntityFeature.SELECT_SOURCE
        return features

    @override
    async def async_added_to_hass(self) -> None:
        """Handle common setup when added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SONOS_MEDIA_UPDATED,
                self.async_write_media_state,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SONOS_FAVORITES_UPDATED}-{self.speaker.household_id}",
                self.async_write_ha_state,
            )
        )

    @callback
    def async_write_media_state(self, uid: str) -> None:
        """Write media state if the provided UID is coordinator of this speaker."""
        if self.coordinator.uid == uid:
            self.async_write_ha_state()

    @property
    @override
    def available(self) -> bool:
        """Return if the media_player is available."""
        return (
            self.speaker.available
            and bool(self.speaker.sonos_group_entities)
            and self.media.playback_status is not None
        )

    @property
    def coordinator(self) -> SonosSpeaker:
        """Return the current coordinator SonosSpeaker."""
        return self.speaker.coordinator or self.speaker

    @property
    @override
    def group_members(self) -> list[str] | None:
        """List of entity_ids which are currently grouped together."""
        return self.speaker.sonos_group_entities

    @override
    def __hash__(self) -> int:
        """Return a hash of self."""
        return hash(self.unique_id)

    @property
    @override
    def state(self) -> MediaPlayerState:
        """Return the state of the entity."""
        if self.media.playback_status in (
            "PAUSED_PLAYBACK",
            "STOPPED",
        ):
            # Sonos can consider itself "paused" but without having media loaded
            # (happens if playing Spotify and via Spotify app
            # you pick another device to play on)
            if self.media.title is None:
                return MediaPlayerState.IDLE
            return MediaPlayerState.PAUSED
        if self.media.playback_status in (
            SONOS_STATE_PLAYING,
            SONOS_STATE_TRANSITIONING,
        ):
            return MediaPlayerState.PLAYING
        return MediaPlayerState.IDLE

    @override
    async def _async_fallback_poll(self) -> None:
        """Retrieve latest state by polling."""
        favorites = self.config_entry.runtime_data.favorites[self.speaker.household_id]
        assert favorites.async_poll
        await favorites.async_poll()
        await self.hass.async_add_executor_job(self._update)

    def _update(self) -> None:
        """Retrieve latest state by polling."""
        self.speaker.update_groups()
        self.speaker.update_volume()
        if self.speaker.is_coordinator:
            self.media.poll_media()

    @property
    @override
    def volume_level(self) -> float | None:
        """Volume level of the media player (0..1)."""
        return self.speaker.volume and self.speaker.volume / 100

    @property
    @override
    def is_volume_muted(self) -> bool | None:
        """Return true if volume is muted."""
        return self.speaker.muted

    @property
    @override
    def shuffle(self) -> bool | None:
        """Shuffling state."""
        return PLAY_MODES[self.media.play_mode][0]

    @property
    @override
    def repeat(self) -> RepeatMode | None:
        """Return current repeat mode."""
        sonos_repeat = PLAY_MODES[self.media.play_mode][1]
        return SONOS_TO_REPEAT[sonos_repeat]

    @property
    def media(self) -> SonosMedia:
        """Return the SonosMedia object from the coordinator speaker."""
        return self.coordinator.media

    @property
    @override
    def media_content_id(self) -> str | None:
        """Content id of current playing media."""
        return self.media.uri

    @property
    @override
    def media_duration(self) -> int | None:
        """Duration of current playing media in seconds."""
        return int(self.media.duration) if self.media.duration else None

    @property
    @override
    def media_position(self) -> int | None:
        """Position of current playing media in seconds."""
        return self.media.position

    @property
    @override
    def media_position_updated_at(self) -> dt.datetime | None:
        """When was the position of the current playing media valid."""
        return self.media.position_updated_at

    @property
    @override
    def media_image_url(self) -> str | None:
        """Image url of current playing media."""
        return self.media.image_url or None

    @property
    @override
    def media_channel(self) -> str | None:
        """Channel currently playing."""
        return self.media.channel or None

    @property
    @override
    def media_playlist(self) -> str | None:
        """Title of playlist currently playing."""
        return self.media.playlist_name

    @property
    @override
    def media_artist(self) -> str | None:
        """Artist of current playing media, music track only."""
        return self.media.artist or None

    @property
    @override
    def media_album_name(self) -> str | None:
        """Album name of current playing media, music track only."""
        return self.media.album_name or None

    @property
    @override
    def media_title(self) -> str | None:
        """Title of current playing media."""
        return self.media.title or None

    @property
    @override
    def source(self) -> str | None:
        """Name of the current input source."""
        return self.media.source_name or None

    @soco_error()
    def volume_up(self) -> None:
        """Volume up media player."""
        self.soco.volume += VOLUME_INCREMENT

    @soco_error()
    def volume_down(self) -> None:
        """Volume down media player."""
        self.soco.volume -= VOLUME_INCREMENT

    @soco_error()
    @override
    def set_volume_level(self, volume: float) -> None:
        """Set volume level, range 0..1."""
        self.soco.volume = round(volume * 100)

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def set_shuffle(self, shuffle: bool) -> None:
        """Enable/Disable shuffle mode."""
        sonos_shuffle = shuffle
        sonos_repeat = PLAY_MODES[self.media.play_mode][1]
        self.coordinator.soco.play_mode = PLAY_MODE_BY_MEANING[
            (sonos_shuffle, sonos_repeat)
        ]

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def set_repeat(self, repeat: RepeatMode) -> None:
        """Set repeat mode."""
        sonos_shuffle = PLAY_MODES[self.media.play_mode][0]
        sonos_repeat = REPEAT_TO_SONOS[repeat]
        self.coordinator.soco.play_mode = PLAY_MODE_BY_MEANING[
            (sonos_shuffle, sonos_repeat)
        ]

    @soco_error()
    @override
    def mute_volume(self, mute: bool) -> None:
        """Mute (true) or unmute (false) media player."""
        self.soco.mute = mute

    @soco_error()
    @override
    def select_source(self, source: str) -> None:
        """Select input source."""
        soco = self.coordinator.soco
        if source == SOURCE_LINEIN:
            soco.switch_to_line_in()
            return

        if source == SOURCE_TV:
            soco.switch_to_tv()
            return

        self._play_favorite_by_name(source)

    def _play_favorite_by_name(self, name: str) -> None:
        """Play a favorite by name."""
        fav = [fav for fav in self.speaker.favorites if fav.title == name]

        if len(fav) != 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_favorite",
                translation_placeholders={
                    "name": name,
                },
            )

        src = fav.pop()
        self._play_favorite(src)

    def _play_favorite(self, favorite: DidlFavorite) -> None:
        """Play a favorite."""
        uri = favorite.reference.get_uri()
        soco = self.coordinator.soco
        if (
            soco.music_source_from_uri(uri)
            in [
                MUSIC_SRC_RADIO,
                MUSIC_SRC_LINE_IN,
            ]
            or favorite.reference.item_class == "object.item.audioItem.audioBook"
        ):
            soco.play_uri(
                uri,
                title=favorite.title,
                meta=favorite.resource_meta_data,
                timeout=LONG_SERVICE_TIMEOUT,
            )
        else:
            soco.clear_queue()
            soco.add_to_queue(favorite.reference, timeout=LONG_SERVICE_TIMEOUT)
            soco.play_from_queue(0)

    @property
    @override
    def source_list(self) -> list[str]:
        """List of available input sources."""
        sources: list[str] = []
        model = self.coordinator.model_name.split()[-1].upper()
        if model in MODELS_LINEIN_ONLY:
            sources = [SOURCE_LINEIN]
        elif model in MODELS_TV_ONLY:
            sources = [SOURCE_TV]
        elif model in MODELS_LINEIN_AND_TV:
            sources = [SOURCE_LINEIN, SOURCE_TV]
        sources.extend(
            fav.title for fav in self.speaker.favorites if fav.title not in sources
        )
        return sources

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def media_play(self) -> None:
        """Send play command."""
        self.coordinator.soco.play()

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def media_stop(self) -> None:
        """Send stop command."""
        self.coordinator.soco.stop()

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def media_pause(self) -> None:
        """Send pause command."""
        self.coordinator.soco.pause()

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def media_next_track(self) -> None:
        """Send next track command."""
        self.coordinator.soco.next()

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def media_previous_track(self) -> None:
        """Send next track command."""
        self.coordinator.soco.previous()

    @soco_error(UPNP_ERRORS_TO_IGNORE)
    @override
    def media_seek(self, position: float) -> None:
        """Send seek command."""
        self.coordinator.soco.seek(str(dt.timedelta(seconds=int(position))))

    @soco_error()
    @override
    def clear_playlist(self) -> None:
        """Clear players playlist."""
        self.coordinator.soco.clear_queue()

    async def async_play_announcement(
        self, media_content_id: str, volume: int | None = None
    ) -> dict[str, str]:
        """Wait for this announcement without falling back to regular playback."""
        websocket = self.speaker.websocket
        assert websocket is not None
        url = async_process_play_media_url(self.hass, media_content_id)
        try:
            async with websocket.track_clip(url, volume=volume) as clip:
                self.speaker.last_announce_id = clip.clip_id
                status = await clip.wait_for_end(timeout=ANNOUNCEMENT_TIMEOUT)
                if self.speaker.last_announce_id == clip.clip_id:
                    self.speaker.last_announce_id = None
                return {"clip_id": clip.clip_id, "status": status}
        except TimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="announcement_timeout"
            ) from err
        except SonosWebsocketError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="announcement_connection_error",
                translation_placeholders={"error": str(err)},
            ) from err

    @override
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Send the play_media command to the media player.

        If media_id is a Plex payload, attempt Plex->Sonos playback.

        If media_id is an Apple Music, Deezer, Sonos, or Tidal share link,
        attempt playback using the respective service.

        If media_type is "playlist", media_id should be a Sonos
        Playlist name.  Otherwise, media_id should be a URI.
        """
        is_radio = False
        mime_type: str | None = None

        if media_source.is_media_source_id(media_id):
            is_radio = media_id.startswith("media-source://radio_browser/")
            media_type = MediaType.MUSIC
            media = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id = async_process_play_media_url(self.hass, media.url)
            mime_type = media.mime_type

        if kwargs.get(MediaPlayerServiceArgument.ANNOUNCE):
            volume = kwargs.get(MediaPlayerServiceArgument.EXTRA, {}).get("volume")
            ext = os.path.splitext(urlparse(media_id).path)[1].lower()
            if ext and ext not in ANNOUNCE_AUDIOCLIP_SUPPORTED_FORMATS:
                _LOGGER.warning(
                    "Sonos AudioClip announce only supports MP3 and WAV; "
                    "%s has extension %s and will be attempted as a clip anyway on %s",
                    media_id,
                    ext,
                    self.speaker.zone_name,
                )
            _LOGGER.debug("Playing %s using websocket audioclip", media_id)
            try:
                assert self.speaker.websocket
                response, data = await self.speaker.websocket.play_clip(
                    async_process_play_media_url(self.hass, media_id),
                    volume=volume,
                )
            except SonosWebsocketError as exc:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="websocket_error",
                ) from exc
            if response.get("success"):
                if data:
                    self.speaker.last_announce_id = data.get(CLIP_ID_KEY)
                return
            if response.get("type") in ANNOUNCE_NOT_SUPPORTED_ERRORS:
                # If the speaker does not support announce do not raise and
                # fall through to_play_media to play the clip directly.
                _LOGGER.debug(
                    "Speaker %s does not support announce, media_id %s response %s",
                    self.speaker.zone_name,
                    media_id,
                    response,
                )
            else:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="announce_media_error",
                    translation_placeholders={
                        "media_id": media_id,
                        "response": response,
                    },
                )

        # Spotify is only imported once set up, as it is heavy to load
        if "spotify" in self.hass.config.components:
            from homeassistant.components import spotify  # noqa: PLC0415

            if spotify.is_spotify_media_type(media_type):
                media_type = spotify.resolve_spotify_media_type(media_type)
                media_id = spotify.spotify_uri_from_media_browser_url(media_id)

        await self.hass.async_add_executor_job(
            partial(
                self._play_media,
                media_type,
                media_id,
                is_radio,
                mime_type,
                **kwargs,
            )
        )

    @soco_error()
    def _play_media(
        self,
        media_type: MediaType | str,
        media_id: str,
        is_radio: bool,
        mime_type: str | None,
        **kwargs: Any,
    ) -> None:
        """Wrap sync calls to async_play_media."""
        _LOGGER.debug("_play_media media_type %s media_id %s", media_type, media_id)
        enqueue = kwargs.get(
            MediaPlayerServiceArgument.ENQUEUE, MediaPlayerEnqueue.REPLACE
        )
        mime_type_kwargs = (
            {} if mime_type is None or is_radio else {"mime_type": mime_type}
        )

        if media_type == "favorite_item_id":
            favorite = self.speaker.favorites.lookup_by_item_id(media_id)
            if favorite is None:
                raise ValueError(f"Missing favorite for media_id: {media_id}")
            self._play_favorite(favorite)
            return

        soco = self.coordinator.soco
        if media_id and media_id.startswith(PLEX_URI_SCHEME):
            # Runs in the executor, only load Plex when playing Plex media
            from homeassistant.components.plex.services import process_plex_payload  # noqa: PLC0415 # pylint: disable=home-assistant-component-root-import

            plex_plugin = self.speaker.plex_plugin
            result = process_plex_payload(
                self.hass, media_type, media_id, supports_playqueues=False
            )
            if result.shuffle:
                self.set_shuffle(True)
            if enqueue == MediaPlayerEnqueue.ADD:
                plex_plugin.add_to_queue(result.media, timeout=LONG_SERVICE_TIMEOUT)
            elif enqueue in (
                MediaPlayerEnqueue.NEXT,
                MediaPlayerEnqueue.PLAY,
            ):
                pos = (self.media.queue_position or 0) + 1
                new_pos = plex_plugin.add_to_queue(
                    result.media, position=pos, timeout=LONG_SERVICE_TIMEOUT
                )
                if enqueue == MediaPlayerEnqueue.PLAY:
                    soco.play_from_queue(new_pos - 1)
            elif enqueue == MediaPlayerEnqueue.REPLACE:
                soco.clear_queue()
                plex_plugin.add_to_queue(result.media, timeout=LONG_SERVICE_TIMEOUT)
                soco.play_from_queue(0)
            return

        share_link = self.coordinator.share_link
        if share_link.is_share_link(media_id):
            title = kwargs.get(MediaPlayerServiceArgument.EXTRA, {}).get("title", "")
            self._play_media_sharelink(
                soco=soco,
                media_type=media_type,
                media_id=media_id,
                enqueue=enqueue,
                title=title,
            )
        elif media_type == MEDIA_TYPE_DIRECTORY:
            self._play_media_directory(
                soco=soco, media_type=media_type, media_id=media_id, enqueue=enqueue
            )
        elif media_type in {MediaType.MUSIC, MediaType.TRACK}:
            # If media ID is a relative URL, we serve it from HA.
            media_id = async_process_play_media_url(self.hass, media_id)

            if enqueue == MediaPlayerEnqueue.ADD:
                soco.add_uri_to_queue(
                    media_id, timeout=LONG_SERVICE_TIMEOUT, **mime_type_kwargs
                )
            elif enqueue in (
                MediaPlayerEnqueue.NEXT,
                MediaPlayerEnqueue.PLAY,
            ):
                pos = (self.media.queue_position or 0) + 1
                new_pos = soco.add_uri_to_queue(
                    media_id,
                    position=pos,
                    timeout=LONG_SERVICE_TIMEOUT,
                    **mime_type_kwargs,
                )
                if enqueue == MediaPlayerEnqueue.PLAY:
                    soco.play_from_queue(new_pos - 1)
            elif enqueue == MediaPlayerEnqueue.REPLACE:
                # Loading reports STOPPED, which must not release the same media
                self.media.played_hass_media_uri = None
                soco.play_uri(media_id, force_radio=is_radio, **mime_type_kwargs)
        elif media_type == MediaType.PLAYLIST:
            if media_id.startswith("S:"):
                playlist = media_browser.get_media(
                    self.media.library, media_id, media_type
                )
            else:
                playlists = soco.get_sonos_playlists(complete_result=True)
                playlist = next((p for p in playlists if p.title == media_id), None)
            if not playlist:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_sonos_playlist",
                    translation_placeholders={
                        "name": media_id,
                    },
                )
            soco.clear_queue()
            soco.add_to_queue(playlist, timeout=LONG_SERVICE_TIMEOUT)
            soco.play_from_queue(0)
        elif media_type in PLAYABLE_MEDIA_TYPES:
            item = media_browser.get_media(self.media.library, media_id, media_type)
            if not item:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_media",
                    translation_placeholders={
                        "media_id": media_id,
                    },
                )
            self._play_media_queue(soco, item, enqueue)
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_content_type",
                translation_placeholders={
                    "media_type": media_type,
                },
            )

    def _play_media_queue(
        self, soco: SoCo, item: DidlObject, enqueue: MediaPlayerEnqueue
    ) -> None:
        """Manage adding, replacing, playing items onto the sonos queue."""
        _LOGGER.debug(
            "_play_media_queue item_id [%s] title [%s] enqueue [%s]",
            item.item_id,
            item.title,
            enqueue,
        )
        if enqueue == MediaPlayerEnqueue.REPLACE:
            soco.clear_queue()

        if enqueue in (MediaPlayerEnqueue.ADD, MediaPlayerEnqueue.REPLACE):
            soco.add_to_queue(item, timeout=LONG_SERVICE_TIMEOUT)
            if enqueue == MediaPlayerEnqueue.REPLACE:
                soco.play_from_queue(0)
        else:
            pos = (self.media.queue_position or 0) + 1
            new_pos = soco.add_to_queue(
                item, position=pos, timeout=LONG_SERVICE_TIMEOUT
            )
            if enqueue == MediaPlayerEnqueue.PLAY:
                soco.play_from_queue(new_pos - 1)

    def _play_media_directory(
        self,
        soco: SoCo,
        media_type: MediaType | str,
        media_id: str,
        enqueue: MediaPlayerEnqueue,
    ) -> None:
        """Play a directory from a music library share."""
        item = media_browser.get_media(self.media.library, media_id, media_type)
        if not item:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_media",
                translation_placeholders={
                    "media_id": media_id,
                },
            )
        self._play_media_queue(soco, item, enqueue)

    def _play_media_sharelink(
        self,
        soco: SoCo,
        media_type: MediaType | str,
        media_id: str,
        enqueue: MediaPlayerEnqueue,
        title: str,
    ) -> None:
        """Play a sharelink."""
        share_link = self.coordinator.share_link
        kwargs = {}
        if title:
            kwargs["dc_title"] = title
        if enqueue == MediaPlayerEnqueue.ADD:
            share_link.add_share_link_to_queue(
                media_id, timeout=LONG_SERVICE_TIMEOUT, **kwargs
            )
        elif enqueue in (
            MediaPlayerEnqueue.NEXT,
            MediaPlayerEnqueue.PLAY,
        ):
            pos = (self.media.queue_position or 0) + 1
            new_pos = share_link.add_share_link_to_queue(
                media_id, position=pos, timeout=LONG_SERVICE_TIMEOUT, **kwargs
            )
            if enqueue == MediaPlayerEnqueue.PLAY:
                soco.play_from_queue(new_pos - 1)
        elif enqueue == MediaPlayerEnqueue.REPLACE:
            soco.clear_queue()
            share_link.add_share_link_to_queue(
                media_id, timeout=LONG_SERVICE_TIMEOUT, **kwargs
            )
            soco.play_from_queue(0)

    @soco_error()
    def set_sleep_timer(self, sleep_time: int) -> None:
        """Set the timer on the player."""
        self.coordinator.soco.set_sleep_timer(sleep_time)

    @soco_error()
    def clear_sleep_timer(self) -> None:
        """Clear the timer on the player."""
        self.coordinator.soco.set_sleep_timer(None)

    @soco_error()
    def set_alarm(
        self,
        alarm_id: int,
        time: dt.datetime | None = None,
        volume: float | None = None,
        enabled: bool | None = None,
        include_linked_zones: bool | None = None,
    ) -> None:
        """Set the alarm clock on the player."""
        household_alarms = self.speaker.alarms.alarms
        household_alarms.update(self.coordinator.soco)
        if (alarm := household_alarms.get(str(alarm_id))) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_alarm_id",
                translation_placeholders={
                    "alarm_id": str(alarm_id),
                },
            )
        if time is not None:
            alarm.start_time = time
        if volume is not None:
            alarm.volume = int(volume * 100)
        if enabled is not None:
            alarm.enabled = enabled
        if include_linked_zones is not None:
            alarm.include_linked_zones = include_linked_zones
        alarm.save()

    @soco_error()
    def play_queue(self, queue_position: int = 0) -> None:
        """Start playing the queue."""
        self.soco.play_from_queue(queue_position)

    @soco_error()
    def remove_from_queue(self, queue_position: int = 0) -> None:
        """Remove item from the queue."""
        self.coordinator.soco.remove_from_queue(queue_position)

    @soco_error()
    def get_queue(self) -> list[dict]:
        """Get the queue."""
        queue: list[DidlMusicTrack] = self.coordinator.soco.get_queue(max_items=0)
        return [
            {
                "media_title": getattr(track, "title", None),
                "media_album_name": getattr(track, "album", None),
                "media_artist": getattr(track, "creator", None),
                "media_content_id": track.get_uri(),
            }
            for track in queue
        ]

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        attributes: dict[str, Any] = {}

        if self.media.queue_position is not None:
            attributes[ATTR_QUEUE_POSITION] = self.media.queue_position

        if self.media.queue_size:
            attributes["queue_size"] = self.media.queue_size

        return attributes

    @override
    async def async_get_browse_image(
        self,
        media_content_type: MediaType | str,
        media_content_id: str,
        media_image_id: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """Fetch media browser image to serve via proxy."""
        if (
            media_content_type in {MediaType.ALBUM, MediaType.ARTIST}
            and media_content_id
        ):
            item = await self.hass.async_add_executor_job(
                media_browser.get_media,
                self.media.library,
                media_content_id,
                MEDIA_TYPES_TO_SONOS[media_content_type],
            )
            if image_url := getattr(item, "album_art_uri", None):
                return await self._async_fetch_image(image_url)
        elif media_content_type == MediaType.TRACK and media_content_id:
            # The speaker serves a track's art from its URI; music service
            # tracks need s=1, local library tracks must not have it.
            is_library = (
                SoCo.music_source_from_uri(media_content_id) == MUSIC_SRC_LIBRARY
            )
            service = "" if is_library else "s=1&"
            image_url = self.media.library.build_album_art_full_uri(
                f"/getaa?{service}u={quote(media_content_id, safe='')}"
            )
            return await self._async_fetch_image(image_url)

        return (None, None)

    @override
    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Implement the websocket media browsing helper."""
        return await media_browser.async_browse_media(
            self.hass,
            self.speaker,
            self.media,
            self.get_browse_image_url,
            media_content_id,
            media_content_type,
        )

    @override
    async def async_search_media(
        self,
        query: SearchMediaQuery,
    ) -> SearchMedia:
        """Search the music library for media matching the query."""
        return await media_browser.async_search_media(
            self.hass,
            self.media,
            self.get_browse_image_url,
            query,
        )

    @override
    async def async_join_players(self, group_members: list[str]) -> None:
        """Join `group_members` as a player group with the current player."""
        speakers = []

        entity_registry = er.async_get(self.hass)
        for entity_id in group_members:
            if not (entity_reg_entry := entity_registry.async_get(entity_id)):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="entity_not_found",
                    translation_placeholders={"entity_id": entity_id},
                )
            if not (
                speaker
                := self.config_entry.runtime_data.unique_id_speaker_mappings.get(
                    entity_reg_entry.unique_id
                )
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="speaker_not_found",
                    translation_placeholders={"entity_id": entity_id},
                )
            if speaker.household_id != self.speaker.household_id:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="join_different_household",
                    translation_placeholders={
                        "entity_id": entity_id,
                        "target_entity_id": self.entity_id,
                    },
                )

            speakers.append(speaker)

        await SonosSpeaker.join_multi(
            self.hass, self.config_entry, self.speaker, speakers
        )

    @override
    async def async_unjoin_player(self) -> None:
        """Remove this player from any group.

        Coalesces all calls within UNJOIN_SERVICE_TIMEOUT to
        allow use of SonosSpeaker.unjoin_multi() which
        optimizes the order in which speakers are removed
        from their groups. Removing coordinators last better
        preserves playqueues on the speakers.
        """
        sonos_data = self.config_entry.runtime_data
        household_id = self.speaker.household_id

        async def async_process_unjoin(now: dt.datetime) -> None:
            """Process the unjoin with all remove requests."""
            unjoin_data = sonos_data.unjoin_data.pop(household_id)
            _LOGGER.debug(
                "Processing unjoins for %s", [x.zone_name for x in unjoin_data.speakers]
            )
            try:
                await SonosSpeaker.unjoin_multi(
                    self.hass, self.config_entry, unjoin_data.speakers
                )
            except (HomeAssistantError, SoCoException, OSError) as err:
                unjoin_data.exception = err
            finally:
                unjoin_data.event.set()

        if unjoin_data := sonos_data.unjoin_data.get(household_id):
            unjoin_data.speakers.append(self.speaker)
        else:
            unjoin_data = sonos_data.unjoin_data[household_id] = UnjoinData(
                speakers=[self.speaker]
            )
            async_call_later(self.hass, UNJOIN_SERVICE_TIMEOUT, async_process_unjoin)

        _LOGGER.debug("Requesting unjoin for %s", self.speaker.zone_name)
        await unjoin_data.event.wait()

        # Re-raise any exception that occurred during processing
        if unjoin_data.exception:
            raise unjoin_data.exception
