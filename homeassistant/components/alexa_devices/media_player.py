"""Media player platform for Alexa Devices."""

from datetime import datetime
from typing import Any, override

from aioamazondevices.exceptions import InvalidInputError
from aioamazondevices.structures import (
    AmazonMediaControls,
    AmazonMediaState,
    AmazonVolumeState,
)

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityDescription,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, LOGGER
from .coordinator import AmazonConfigEntry, AmazonDevicesCoordinator, alexa_api_call
from .entity import AmazonEntity

PARALLEL_UPDATES = 1

STANDARD_SUPPORTED_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.STOP
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmazonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Alexa Devices media player entities from a config entry."""
    coordinator = entry.runtime_data

    known_devices: set[str] = set()

    def _check_device() -> None:
        """Add entities for newly discovered devices."""
        new_entities: list[AlexaDevicesMediaPlayer] = []

        known_devices.intersection_update(coordinator.data)
        for serial_num, device in coordinator.data.items():
            if serial_num in known_devices or not device.media_player_supported:
                continue

            known_devices.add(serial_num)
            new_entities.append(
                AlexaDevicesMediaPlayer(
                    coordinator, serial_num, MediaPlayerEntityDescription(key="media")
                )
            )

        if new_entities:
            async_add_entities(new_entities)

    remove_listener = coordinator.async_add_listener(_check_device)
    entry.async_on_unload(remove_listener)
    _check_device()


class AlexaDevicesMediaPlayer(AmazonEntity, MediaPlayerEntity):
    """Representation of an Alexa device media player."""

    _attr_name = None  # Uses the device name
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_volume_step = 0.05

    def __init__(
        self,
        coordinator: AmazonDevicesCoordinator,
        serial_num: str,
        description: MediaPlayerEntityDescription,
    ) -> None:
        """Initialize."""
        self._prev_volume: int | None = None
        super().__init__(coordinator, serial_num, description)

    @property
    def media_state(self) -> AmazonMediaState | None:
        """Return the media state relating to device."""
        return self.coordinator.media_states.get(self._serial_num)

    @property
    def volume_state(self) -> AmazonVolumeState | None:
        """Volume settings for device."""
        return self.coordinator.volume_states.get(self._serial_num)

    @property
    @override
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Return dynamically supported features based on current media."""
        features = STANDARD_SUPPORTED_FEATURES

        if self.device.voice_control_supported:
            features |= MediaPlayerEntityFeature.PLAY_MEDIA

        if self.media_state is None:
            return features

        if self.media_state.pause_enabled:
            features |= MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE

        if self.media_state.next_enabled:
            features |= MediaPlayerEntityFeature.NEXT_TRACK

        if self.media_state.previous_enabled:
            features |= MediaPlayerEntityFeature.PREVIOUS_TRACK

        if self.media_state.shuffle_enabled:
            features |= MediaPlayerEntityFeature.SHUFFLE_SET

        return features

    @property
    @override
    def state(self) -> MediaPlayerState | None:
        """Return the current state of the player."""
        if not self.media_state:
            return MediaPlayerState.IDLE
        if self.media_state.player_state == "PLAYING":
            return MediaPlayerState.PLAYING
        if self.media_state.player_state == "PAUSED":
            return MediaPlayerState.PAUSED

        return MediaPlayerState.IDLE

    @property
    @override
    def volume_level(self) -> float | None:
        """Return the volume level (0.0 to 1.0)."""
        if not self.volume_state or self.volume_state.volume is None:
            return None
        return self.volume_state.volume / 100

    @property
    @override
    def is_volume_muted(self) -> bool | None:
        """Return True if the volume is muted."""
        if not self.volume_state or self.volume_state.volume is None:
            return None
        # is_muted is True when Alexa has muted the device
        # volume == 0 is where we have muted by setting volume to 0
        return self.volume_state.is_muted or self.volume_state.volume == 0

    @property
    @override
    def media_title(self) -> str | None:
        """Track title."""
        if not self.media_state:
            return None
        return self.media_state.now_playing_title

    @property
    @override
    def media_artist(self) -> str | None:
        """Artist name."""
        if not self.media_state:
            return None
        return self.media_state.now_playing_line1

    @property
    @override
    def media_album_name(self) -> str | None:
        """Album name."""
        if not self.media_state:
            return None
        return self.media_state.now_playing_line2

    @property
    @override
    def media_image_url(self) -> str | None:
        """Album art URL."""
        if not self.media_state:
            return None
        return self.media_state.now_playing_url

    @property
    @override
    def media_duration(self) -> int | None:
        """Duration in seconds."""
        if not self.media_state:
            return None
        return self.media_state.media_length

    @property
    @override
    def media_position(self) -> int | None:
        """Current playback position in seconds."""
        if not self.media_state:
            return None
        return self.media_state.media_position

    @property
    @override
    def media_position_updated_at(self) -> datetime | None:
        """When media_position was last updated — HA uses this to interpolate the progress bar."""
        if not self.media_state or self.media_state.media_position is None:
            return None
        return self.media_state.media_position_updated_at

    @property
    @override
    def media_content_type(self) -> MediaType | None:
        """Content type — tells HA what kind of media is playing."""
        if self.state in (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED):
            return MediaType.MUSIC
        return None

    @property
    @override
    def shuffle(self) -> bool | None:
        """Return True if shuffle is enabled."""
        if not self.media_state:
            return None
        return self.media_state.shuffle_on

    @override
    async def async_play_media(
        self,
        media_type: MediaType | str,
        media_id: str,
        enqueue: MediaPlayerEnqueue | None = None,
        announce: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """Play a piece of media."""
        provider = media_type.value if isinstance(media_type, MediaType) else media_type
        await self.async_call_alexa_music(media_id, provider)

    async def async_call_alexa_music(
        self, search_phrase: str, provider_id: str
    ) -> None:
        """Call alexa music."""
        async with alexa_api_call(self.coordinator):
            try:
                await self.coordinator.api.call_alexa_music(
                    self.device, search_phrase, provider_id
                )
            except InvalidInputError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_music_provider",
                    translation_placeholders={"provider": provider_id},
                ) from err

    async def async_set_device_volume(self, volume: int) -> None:
        """Set the device volume."""
        LOGGER.debug(
            "Setting volume for %s to %s%%",
            self.device.serial_number,
            volume,
        )
        async with alexa_api_call(self.coordinator):
            await self.coordinator.api.set_device_volume(self.device, volume)

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume level (0.0 to 1.0)."""
        device_volume = round(volume * 100)
        await self.async_set_device_volume(device_volume)

    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or un-mute the volume."""
        # Whilst you can mute a device by asking it there appears to be
        # no way to do this programmatically so set volume to 0
        if not self.volume_state or self.volume_state.volume is None:
            return
        if mute:
            self._prev_volume = self.volume_state.volume
            await self.async_set_volume_level(0)
            return

        if self.volume_state.is_muted and self._prev_volume is None:
            # is muted by Alexa which we can see but not control
            # when muted this way, volume is still set
            # changing volume will unmute
            # if HA set volume to 0 then Alexa muted we just default to 30%
            self._prev_volume = self.volume_state.volume or 30
        if self._prev_volume is None:
            return
        target_volume = self._prev_volume
        await self.async_set_volume_level(target_volume / 100)
        self._prev_volume = None

    async def _send_media_command(
        self, command: AmazonMediaControls, *, command_setting: bool | None = None
    ) -> None:
        LOGGER.debug(
            "Sending media command '%s' to %s", command, self.device.serial_number
        )
        async with alexa_api_call(self.coordinator):
            await self.coordinator.api.send_media_command(
                self.device, command, command_setting=command_setting
            )

    @override
    async def async_media_stop(self) -> None:
        """Send stop command."""
        await self._send_media_command(AmazonMediaControls.Stop)

    @override
    async def async_media_pause(self) -> None:
        """Send pause command."""
        await self._send_media_command(AmazonMediaControls.Pause)

    @override
    async def async_media_play(self) -> None:
        """Send play command."""
        await self._send_media_command(AmazonMediaControls.Play)

    @override
    async def async_media_next_track(self) -> None:
        """Send next track command."""
        await self._send_media_command(AmazonMediaControls.Next)

    @override
    async def async_media_previous_track(self) -> None:
        """Send previous track command."""
        await self._send_media_command(AmazonMediaControls.Previous)

    @override
    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Send shuffle command."""
        await self._send_media_command(
            AmazonMediaControls.Shuffle, command_setting=shuffle
        )
