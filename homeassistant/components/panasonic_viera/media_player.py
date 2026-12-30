"""Media player support for Panasonic Viera TV."""

import logging
from typing import Any, override

from panasonic_viera import Keys

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    async_process_play_media_url,
)
from homeassistant.const import CONF_MAC, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PanasonicVieraConfigEntry, Remote
from .const import (
    ATTR_DEVICE_INFO,
    ATTR_MODEL_NUMBER,
    ATTR_UDN,
    CONF_INPUT_SOURCES,
    DEFAULT_MANUFACTURER,
    DEFAULT_MODEL_NUMBER,
    DOMAIN,
    INPUT_KEYS,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: PanasonicVieraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Panasonic Viera TV from a config entry."""

    config = config_entry.data

    remote = config_entry.runtime_data
    name = config[CONF_NAME]
    device_info = config[ATTR_DEVICE_INFO]
    mac = config.get(CONF_MAC)

    tv_device = PanasonicVieraTVEntity(
        remote, name, device_info, mac, config_entry.options.get(CONF_INPUT_SOURCES, {})
    )
    async_add_entities([tv_device])


class PanasonicVieraTVEntity(MediaPlayerEntity):
    """Representation of a Panasonic Viera TV."""

    _attr_supported_features = (
        MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.BROWSE_MEDIA
    )
    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.TV

    def __init__(
        self,
        remote: Remote,
        name: str,
        device_info: dict[str, Any] | None,
        mac: str | None,
        input_sources: dict[str, str],
    ) -> None:
        """Initialize the entity."""
        self._remote = remote
        self._input_sources = input_sources
        self._last_input: str | None = None
        if device_info is not None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device_info[ATTR_UDN])},
                connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
                manufacturer=device_info.get("manufacturer", DEFAULT_MANUFACTURER),
                model=device_info.get(ATTR_MODEL_NUMBER, DEFAULT_MODEL_NUMBER),
                name=name,
            )
            self._attr_unique_id = device_info[ATTR_UDN]
        else:
            self._attr_name = name

    @property
    @override
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Flag media player features that are supported."""
        features = self._attr_supported_features
        if self.source_list:
            features |= MediaPlayerEntityFeature.SELECT_SOURCE
        return features

    @property
    @override
    def state(self) -> MediaPlayerState | None:
        """Return the state of the device."""
        return self._remote.state

    @property
    @override
    def available(self) -> bool:
        """Return True if the device is available."""
        return self._remote.available

    @property
    @override
    def volume_level(self) -> float | None:
        """Volume level of the media player (0..1)."""
        return self._remote.volume

    @property
    @override
    def is_volume_muted(self) -> bool | None:
        """Boolean if volume is currently muted."""
        return self._remote.muted

    @property
    @override
    def source(self) -> str | None:
        """Name of the current input source."""
        if self._remote.source_list:
            return self._remote.source
        return self._last_input

    @property
    @override
    def source_list(self) -> list[str] | None:
        """List of available input sources."""
        return self._remote.source_list or list(self._input_sources) or None

    async def async_update(self) -> None:
        """Retrieve the latest data."""
        await self._remote.async_update()

    @override
    async def async_turn_on(self) -> None:
        """Turn on the media player."""
        await self._remote.async_turn_on(context=self._context)

    @override
    async def async_turn_off(self) -> None:
        """Turn off media player."""
        await self._remote.async_turn_off()

    @override
    async def async_volume_up(self) -> None:
        """Volume up the media player."""
        await self._remote.async_send_key(Keys.VOLUME_UP)

    @override
    async def async_volume_down(self) -> None:
        """Volume down media player."""
        await self._remote.async_send_key(Keys.VOLUME_DOWN)

    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Send mute command."""
        await self._remote.async_set_mute(mute)

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level, range 0..1."""
        await self._remote.async_set_volume(volume)

    @override
    async def async_media_play_pause(self) -> None:
        """Simulate play pause media player."""
        if self._remote.playing:
            await self._remote.async_send_key(Keys.PAUSE)
            self._remote.playing = False
        else:
            await self._remote.async_send_key(Keys.PLAY)
            self._remote.playing = True

    @override
    async def async_media_play(self) -> None:
        """Send play command."""
        await self._remote.async_send_key(Keys.PLAY)
        self._remote.playing = True

    @override
    async def async_media_pause(self) -> None:
        """Send pause command."""
        await self._remote.async_send_key(Keys.PAUSE)
        self._remote.playing = False

    @override
    async def async_select_source(self, source: str) -> None:
        """Select input source."""
        if self._remote.source_list:
            await self._remote.async_select_source(source)
            return
        if source not in self._input_sources:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_input",
                translation_placeholders={"source": source},
            )
        if self._remote.state is not MediaPlayerState.ON:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="tv_off"
            )
        await self._remote.async_send_key(INPUT_KEYS[self._input_sources[source]])
        self._last_input = source

    @override
    async def async_media_stop(self) -> None:
        """Stop playback."""
        await self._remote.async_send_key(Keys.STOP)

    @override
    async def async_media_next_track(self) -> None:
        """Send the fast forward command."""
        await self._remote.async_send_key(Keys.FAST_FORWARD)

    @override
    async def async_media_previous_track(self) -> None:
        """Send the rewind command."""
        await self._remote.async_send_key(Keys.REWIND)

    @override
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play media."""
        if media_source.is_media_source_id(media_id):
            media_type = MediaType.URL
            play_item = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id = play_item.url

        if media_type != MediaType.URL:
            _LOGGER.warning("Unsupported media_type: %s", media_type)
            return

        media_id = async_process_play_media_url(self.hass, media_id)
        await self._remote.async_play_media(MediaType.URL, media_id)

    @override
    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Implement the websocket media browsing helper."""
        return await media_source.async_browse_media(self.hass, media_content_id)
