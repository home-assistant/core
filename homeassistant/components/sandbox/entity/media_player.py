"""Sandbox proxy for ``media_player`` entities."""

from typing import Any, override

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerState,
    MediaType,
    RepeatMode,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.exceptions import HomeAssistantError

from . import SandboxProxyEntity


def _browse_media_from_dict(data: dict[str, Any]) -> BrowseMedia:
    """Rebuild a :class:`BrowseMedia` tree from its ``as_dict`` shape."""
    children = data.get("children")
    return BrowseMedia(
        media_class=data["media_class"],
        media_content_id=data["media_content_id"],
        media_content_type=data["media_content_type"],
        title=data["title"],
        can_play=bool(data["can_play"]),
        can_expand=bool(data["can_expand"]),
        children=(
            [_browse_media_from_dict(child) for child in children] if children else None
        ),
        children_media_class=data.get("children_media_class"),
        thumbnail=data.get("thumbnail"),
        not_shown=int(data.get("not_shown") or 0),
        can_search=bool(data.get("can_search", False)),
    )


def _search_media_from_dict(data: dict[str, Any]) -> SearchMedia:
    """Rebuild a :class:`SearchMedia` from its ``as_dict`` shape."""
    return SearchMedia(
        result=[_browse_media_from_dict(item) for item in data.get("result", [])]
    )


# pylint: disable-next=home-assistant-enforce-class-module
class SandboxMediaPlayerEntity(SandboxProxyEntity, MediaPlayerEntity):
    """Proxy for a ``media_player`` entity in a sandbox."""

    _features_flag = MediaPlayerEntityFeature

    @property
    @override
    def state(self) -> MediaPlayerState | None:
        """Return the cached state."""
        value = self._state_cache.get("state")
        if value is None or value == "unavailable":
            return None
        try:
            return MediaPlayerState(value)
        except ValueError:
            return None

    @property
    @override
    def volume_level(self) -> float | None:
        """Return the cached volume level."""
        value = self._state_cache.get(
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        )
        return None if value is None else float(value)

    @property
    @override
    def is_volume_muted(self) -> bool | None:
        """Return the cached mute state."""
        value = self._state_cache.get(
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        )
        return None if value is None else bool(value)

    @property
    @override
    def media_content_id(self) -> str | None:
        """Return cached media_content_id."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID)

    @property
    @override
    def media_content_type(self) -> str | None:
        """Return cached media_content_type."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)

    @property
    @override
    def media_duration(self) -> int | None:
        """Return cached media_duration."""
        value = self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_DURATION)
        return None if value is None else int(value)

    @property
    @override
    def media_position(self) -> int | None:
        """Return cached media_position."""
        value = self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_POSITION)
        return None if value is None else int(value)

    @property
    @override
    def media_title(self) -> str | None:
        """Return cached media_title."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_TITLE)

    @property
    @override
    def media_artist(self) -> str | None:
        """Return cached media_artist."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_ARTIST)

    @property
    @override
    def media_album_name(self) -> str | None:
        """Return cached media_album_name."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME)

    @property
    @override
    def media_album_artist(self) -> str | None:
        """Return cached media_album_artist."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_ALBUM_ARTIST)

    @property
    @override
    def media_track(self) -> int | None:
        """Return cached media_track."""
        value = self._state_cache.get(MediaPlayerEntityStateAttribute.MEDIA_TRACK)
        return None if value is None else int(value)

    @property
    @override
    def source(self) -> str | None:
        """Return cached source."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.INPUT_SOURCE)

    @property
    @override
    def source_list(self) -> list[str] | None:
        """Return cached source list."""
        value = self._state_cache.get(
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST,
            self.description.capabilities.get(
                MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
            ),
        )
        return list(value) if value else None

    @property
    @override
    def sound_mode(self) -> str | None:
        """Return cached sound_mode."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.SOUND_MODE)

    @property
    @override
    def sound_mode_list(self) -> list[str] | None:
        """Return cached sound_mode_list."""
        value = self._state_cache.get(
            MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST,
            self.description.capabilities.get(
                MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST
            ),
        )
        return list(value) if value else None

    @property
    @override
    def app_id(self) -> str | None:
        """Return cached app_id."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.APP_ID)

    @property
    @override
    def app_name(self) -> str | None:
        """Return cached app_name."""
        return self._state_cache.get(MediaPlayerEntityStateAttribute.APP_NAME)

    @override
    async def async_turn_on(self) -> None:
        """Forward turn_on."""
        await self._call_service("turn_on")

    @override
    async def async_turn_off(self) -> None:
        """Forward turn_off."""
        await self._call_service("turn_off")

    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Forward volume_mute."""
        await self._call_service("volume_mute", is_volume_muted=mute)

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Forward volume_set."""
        await self._call_service("volume_set", volume_level=volume)

    @override
    async def async_media_play(self) -> None:
        """Forward media_play."""
        await self._call_service("media_play")

    @override
    async def async_media_pause(self) -> None:
        """Forward media_pause."""
        await self._call_service("media_pause")

    @override
    async def async_media_stop(self) -> None:
        """Forward media_stop."""
        await self._call_service("media_stop")

    @override
    async def async_media_next_track(self) -> None:
        """Forward media_next_track."""
        await self._call_service("media_next_track")

    @override
    async def async_media_previous_track(self) -> None:
        """Forward media_previous_track."""
        await self._call_service("media_previous_track")

    @override
    async def async_media_seek(self, position: float) -> None:
        """Forward media_seek."""
        await self._call_service("media_seek", seek_position=position)

    @override
    async def async_play_media(
        self, media_type: str, media_id: str, **kwargs: Any
    ) -> None:
        """Forward play_media."""
        await self._call_service(
            "play_media",
            media_content_type=media_type,
            media_content_id=media_id,
            **kwargs,
        )

    @override
    async def async_select_source(self, source: str) -> None:
        """Forward select_source."""
        await self._call_service("select_source", source=source)

    @override
    async def async_select_sound_mode(self, sound_mode: str) -> None:
        """Forward select_sound_mode."""
        await self._call_service("select_sound_mode", sound_mode=sound_mode)

    @override
    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Browse via the ``media_player.browse_media`` service."""
        service_data: dict[str, Any] = {}
        if media_content_type is not None:
            service_data["media_content_type"] = media_content_type
        if media_content_id is not None:
            service_data["media_content_id"] = media_content_id
        response = await self._call_service(
            "browse_media", return_response=True, **service_data
        )
        entity_response = response.get(self.description.sandbox_entity_id)
        if not entity_response:
            raise HomeAssistantError("Sandbox returned no browse_media result")
        return _browse_media_from_dict(entity_response)

    @override
    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        """Search via ``EntityQuery`` against the real entity."""
        args: dict[str, Any] = {"search_query": query.search_query}
        if query.media_content_type is not None:
            args["media_content_type"] = query.media_content_type
        if query.media_content_id is not None:
            args["media_content_id"] = query.media_content_id
        if query.media_filter_classes is not None:
            args["media_filter_classes"] = [
                getattr(item, "value", item) for item in query.media_filter_classes
            ]
        response = await self._entity_query("async_internal_search_media", **args)
        return _search_media_from_dict(response or {})

    @override
    async def async_clear_playlist(self) -> None:
        """Forward clear_playlist."""
        await self._call_service("clear_playlist")

    @override
    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Forward shuffle_set."""
        await self._call_service("shuffle_set", shuffle=shuffle)

    @override
    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        """Forward repeat_set."""
        await self._call_service("repeat_set", repeat=repeat)
