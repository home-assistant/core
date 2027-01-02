"""Control an explicitly authorized Companion native audio player."""

from dataclasses import replace
import mimetypes
from typing import Any, override
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
    async_process_play_media_url,
)
from homeassistant.const import ATTR_DEVICE_ID, EVENT_COMPONENT_LOADED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.setup import EventComponentLoaded

from .config_entry import MobileAppConfigEntry
from .helpers import device_info
from .native_audio import NativeAudioChannel

_AUDIO_MEDIA_CLASSES = {
    MediaClass.ALBUM,
    MediaClass.ARTIST,
    MediaClass.COMPOSER,
    MediaClass.CONTRIBUTING_ARTIST,
    MediaClass.GENRE,
    MediaClass.MUSIC,
    MediaClass.PLAYLIST,
    MediaClass.PODCAST,
    MediaClass.TRACK,
}
_HLS_MIME_TYPES = {"application/vnd.apple.mpegurl", "application/x-mpegurl"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MobileAppConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a player only after the device opts in to native remote control."""
    channel = entry.runtime_data
    added = False

    @callback
    def maybe_add() -> None:
        nonlocal added
        if not added and channel.connection is not None:
            added = True
            async_add_entities([MobileAppMediaPlayer(entry, channel)])

    entry.async_on_unload(channel.listen(maybe_add))
    maybe_add()


class MobileAppMediaPlayer(MediaPlayerEntity):
    """A mobile device's authorized, currently reachable native queue."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.PLAY_MEDIA
    )

    def __init__(
        self, entry: MobileAppConfigEntry, channel: NativeAudioChannel
    ) -> None:
        """Associate the player with the existing mobile_app device."""
        self._channel = channel
        self._attr_unique_id = f"{entry.data[ATTR_DEVICE_ID]}_native_audio"
        self._attr_device_info = device_info(entry.data)

    @override
    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._channel.listen(self._update))
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_COMPONENT_LOADED, self._component_loaded)
        )
        self._update()

    @property
    @override
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Only advertise media source features while the integration is loaded."""
        features = super().supported_features
        if media_source.DOMAIN in self.hass.config.top_level_components:
            features |= (
                MediaPlayerEntityFeature.BROWSE_MEDIA
                | MediaPlayerEntityFeature.SEARCH_MEDIA
            )
        return features

    @callback
    def _component_loaded(self, event: Event[EventComponentLoaded]) -> None:
        if event.data["component"] == media_source.DOMAIN:
            self.async_write_ha_state()

    @callback
    def _update(self) -> None:
        state = self._channel.state
        self._attr_available = state is not None and state["session_id"] is not None
        if state is not None:
            self._attr_state = {
                "playing": MediaPlayerState.PLAYING,
                "paused": MediaPlayerState.PAUSED,
                "buffering": MediaPlayerState.BUFFERING,
            }.get(state["state"], MediaPlayerState.IDLE)
            item = state.get("current_item", {})
            self._attr_media_content_id = item.get("id")
            self._attr_media_content_type = "queue_item" if item else None
            self._attr_media_title = item.get("title")
            self._attr_media_artist = item.get("artist")
            self._attr_media_album_name = item.get("album")
            self._attr_media_position = state["position"]
            self._attr_media_position_updated_at = self._channel.updated_at
            self._attr_media_duration = state.get("duration")
            self._attr_volume_level = state["volume"]
            self._attr_extra_state_attributes = {
                "session_id": state["session_id"],
                "queue_revision": state["queue_revision"],
                "queue_length": state["queue_length"],
                "native_audio_state": state["state"],
                "native_audio_error": state.get("error"),
            }
        self.async_write_ha_state()

    @override
    async def async_media_play(self) -> None:
        await self._channel.command("resume")

    @override
    async def async_media_pause(self) -> None:
        await self._channel.command("pause")

    @override
    async def async_media_stop(self) -> None:
        await self._channel.command("stop")

    @override
    async def async_media_next_track(self) -> None:
        await self._channel.command("next")

    @override
    async def async_media_previous_track(self) -> None:
        await self._channel.command("previous")

    @override
    async def async_media_seek(self, position: float) -> None:
        await self._channel.command("seek", {"position": position})

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        await self._channel.command("volume", {"volume": volume})

    @override
    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Browse Home Assistant media sources, not media stored on the phone."""
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=_is_audio_media,
        )

    @override
    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        """Search Home Assistant media sources for audio."""
        classes = {*_AUDIO_MEDIA_CLASSES, MediaClass.DIRECTORY}
        if query.media_filter_classes:
            classes = classes.intersection(query.media_filter_classes)
            if not classes:
                return SearchMedia(result=[])
        result = await media_source.async_search_media(
            self.hass,
            query.media_content_id,
            replace(query, media_filter_classes=sorted(classes)),
        )
        return SearchMedia(
            version=result.version,
            result=[
                item
                for item in result.result
                if (not query.media_filter_classes or item.media_class in classes)
                and (item.can_expand or _is_audio_media(item))
            ],
        )

    @override
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a media source or URL on the authorized native player."""
        enqueue = kwargs.get("enqueue")
        if enqueue not in (None, MediaPlayerEnqueue.REPLACE):
            raise ServiceValidationError(
                "Native audio only supports replacing the current media"
            )
        if not media_id:
            raise ServiceValidationError("Native audio requires a valid HTTP media URL")
        if media_type == "queue_item":
            await self._channel.command("select", {"item_id": media_id})
            return

        title = "Audio"
        if media_source.is_media_source_id(media_id):
            play_item = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_url = async_process_play_media_url(
                self.hass,
                play_item.url,
                allow_relative_url=self._channel.supports_server_paths,
            )
            mime_type = play_item.mime_type.lower()
        else:
            media_type_value = str(media_type).lower()
            if media_type_value not in (
                MediaType.MUSIC,
                MediaType.URL,
            ) and not (
                media_type_value.startswith("audio/")
                or media_type_value in _HLS_MIME_TYPES
            ):
                raise ServiceValidationError("Native audio only supports audio media")
            media_url = async_process_play_media_url(
                self.hass,
                media_id,
                allow_relative_url=self._channel.supports_server_paths,
            )
            mime_type = (
                media_type_value
                if media_type_value.startswith("audio/")
                or media_type_value in _HLS_MIME_TYPES
                else (mimetypes.guess_type(urlsplit(media_url).path)[0] or "audio/mpeg")
            )

        parsed_url = urlsplit(media_url)
        is_server_path = (
            media_url.startswith("/")
            and not media_url.startswith("//")
            and "\\" not in media_url
            and not parsed_url.scheme
            and not parsed_url.netloc
        )
        if parsed_url.fragment or not (
            is_server_path
            or (
                parsed_url.scheme in ("http", "https")
                and parsed_url.hostname
                and parsed_url.username is None
                and parsed_url.password is None
            )
        ):
            raise ServiceValidationError("Native audio requires a valid HTTP media URL")
        if not (mime_type.startswith("audio/") or mime_type in _HLS_MIME_TYPES):
            raise ServiceValidationError("Native audio only supports audio media")

        title = unquote(parsed_url.path.rsplit("/", 1)[-1]) or title
        await self._channel.command(
            "play_media",
            {
                "item": {
                    "id": uuid4().hex,
                    "title": title,
                    "resource": {
                        "server_path" if is_server_path else "url": media_url,
                        "mime_type": mime_type,
                    },
                }
            },
        )


def _is_audio_media(item: BrowseMedia) -> bool:
    """Keep playable audio media while allowing music-library categories."""
    return (
        item.media_content_type.startswith("audio/")
        or item.media_class in _AUDIO_MEDIA_CLASSES
    )
