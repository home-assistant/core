"""Media player for the LibreSync integration."""

from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from typing import Any, override

from aiolibresync import DeviceState, LibreSyncClient, NowPlaying, PlayState

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util

from . import LibreSyncConfigEntry
from .const import DOMAIN
from .entity import LibreSyncEntity, handle_errors

PARALLEL_UPDATES = 1

# The hub pushes the position about once a second while playing. A push that
# lands within this distance of where the frontend extrapolates it is not
# written, so a playing track is not a state write every second.
POSITION_TOLERANCE_MS = 1500

STATES = {
    PlayState.PLAYING: MediaPlayerState.PLAYING,
    PlayState.PAUSED: MediaPlayerState.PAUSED,
    PlayState.IDLE: MediaPlayerState.IDLE,
    PlayState.LOADING: MediaPlayerState.BUFFERING,
}

# The hub reports its sources by name, and the names differ between models. The known ones
# are shown under a translation key; any other passes through as the hub names it.
SOURCE_KEYS = {
    "AUX": "aux",
    "Bluetooth": "bluetooth",
    "COAX": "coaxial",
    "eARC": "earc",
    "HDMI": "hdmi",
    "Line": "line",
    "OPT1": "optical_1",
    "OPT2": "optical_2",
    "OPT3": "optical_3",
    "PC/MAC": "pc_mac",
    "Streaming": "streaming",
    "USB": "usb",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LibreSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the media player."""
    assert entry.unique_id is not None
    async_add_entities(
        [LibreSyncMediaPlayer(entry.runtime_data, entry.unique_id, entry.title)]
    )


def _source_key(name: str) -> str:
    """Return the translation key of a source, or its name if it has none."""
    return SOURCE_KEYS.get(name, name)


@dataclass
class _MuteStoredData(ExtraStoredData):
    """The volume a simulated mute restores."""

    muted_volume: int | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return the stored data."""
        return asdict(self)


class LibreSyncMediaPlayer(LibreSyncEntity, MediaPlayerEntity, RestoreEntity):
    """A LibreSync hub.

    There is no turn on or off: the hub's power command is a stop that ends
    the session, and when playback starts on a hub that is off, power on is
    reported last, as a consequence rather than a cause.

    Mute is simulated: the volume is set to zero and restored on unmute. The
    saved volume survives a restart if the hub is still at zero.
    """

    _attr_name = None
    _attr_translation_key = "hub"
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_media_content_type = MediaType.MUSIC
    _attr_supported_features = (
        MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
    )

    def __init__(self, client: LibreSyncClient, unique_id: str, name: str) -> None:
        """Initialize the media player."""
        super().__init__(client, unique_id, name)
        self._attr_unique_id = unique_id
        # The volume to restore on unmute, None while not muted by us.
        self._muted_volume: int | None = None
        # A saved volume from before a restart, until the hub reports its own.
        self._restored_muted_volume: int | None = None
        self._written = client.state
        self._received_position_ms = client.state.position_ms
        self._take_position(client.state)

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe, and take back a simulated mute the hub still holds."""
        await super().async_added_to_hass()
        if (stored := await self.async_get_last_extra_data()) is not None and (
            isinstance(volume := stored.as_dict().get("muted_volume"), int)
        ):
            self._restored_muted_volume = volume
            self._take_back_mute(self.snapshot.volume)

    def _take_back_mute(self, volume: int | None) -> None:
        """Take back a restored mute if the hub reports it is still at zero.

        The hub reports its volume just after it connects, so this waits for it.
        """
        if self._restored_muted_volume is None or volume is None:
            return
        if volume == 0:
            self._muted_volume = self._restored_muted_volume
        self._restored_muted_volume = None

    @property
    @override
    def extra_restore_state_data(self) -> _MuteStoredData:
        """Return the volume a simulated mute restores."""
        if self._muted_volume is None:
            return _MuteStoredData(self._restored_muted_volume)
        return _MuteStoredData(self._muted_volume)

    @callback
    @override
    def _handle_state(self, state: DeviceState) -> None:
        """Write the new state, unless only the position moved, as expected."""
        self._take_back_mute(state.volume)
        received = self._received_position_ms
        self._received_position_ms = state.position_ms
        if self._position_on_course(state):
            return
        # A volume set elsewhere while muted cancels the mute.
        if self._muted_volume is not None and state.volume not in (0, None):
            self._muted_volume = None
        # A write for another reason keeps the time the position was read,
        # unless the position changed since the last push, or playback started
        # or stopped: the frontend extrapolates from that time only while
        # playing. The last push, not the last write, since a position pushed
        # on course is not written.
        playing = state.playback is PlayState.PLAYING
        was_playing = self._written.playback is PlayState.PLAYING
        if state.position_ms != received or playing != was_playing:
            self._take_position(state)
        self._written = state
        # A seek back to the written position still needs the new time.
        self.async_write_ha_state()

    def _take_position(self, state: DeviceState) -> None:
        """Publish the position together with the time it was read.

        The time is moved back by the fraction of a second that the whole
        seconds leave out, so the frontend's extrapolation is exact.
        """
        position = state.position_ms
        if position is None:
            self._attr_media_position = None
            self._attr_media_position_updated_at = None
        else:
            self._attr_media_position = position // 1000
            self._attr_media_position_updated_at = dt_util.utcnow() - timedelta(
                milliseconds=position % 1000
            )

    def _position_on_course(self, state: DeviceState) -> bool:
        """Return whether the position is all that changed, as extrapolated.

        The frontend extrapolates only while playing.
        """
        written = self._written
        shown = self._attr_media_position
        updated_at = self._attr_media_position_updated_at
        if (
            self.state is not MediaPlayerState.PLAYING
            or state.position_ms is None
            or shown is None
            or updated_at is None
            or replace(state, position_ms=written.position_ms) != written
        ):
            return False
        elapsed = dt_util.utcnow() - updated_at
        expected = shown * 1000 + elapsed.total_seconds() * 1000
        return abs(state.position_ms - expected) < POSITION_TOLERANCE_MS

    @property
    def _track(self) -> NowPlaying:
        """Return the current track, empty when there is none."""
        return self.snapshot.now_playing or NowPlaying()

    @property
    @override
    def state(self) -> MediaPlayerState | None:
        """Return the playback state.

        This comes from the audio activity report, which is right on every
        input. The renderer's own play state reports playing on any physical
        input, whether or not anything is connected.
        """
        playback = self.snapshot.playback
        return STATES.get(playback) if playback is not None else None

    @property
    @override
    def source(self) -> str | None:
        """Return the selected source."""
        source = self.snapshot.source
        return _source_key(source.name) if source is not None else None

    @property
    @override
    def source_list(self) -> list[str]:
        """Return the sources the hub itself reports."""
        return [_source_key(source.name) for source in self.snapshot.sources]

    @property
    @override
    def volume_level(self) -> float | None:
        """Return the volume, 0 to 1."""
        volume = self.snapshot.volume
        return volume / 100 if volume is not None else None

    @property
    @override
    def is_volume_muted(self) -> bool | None:
        """Return whether the hub is muted, by us or by its remote or app."""
        if self._muted_volume is not None:
            return True
        return self.snapshot.muted

    @property
    @override
    def media_title(self) -> str | None:
        """Return the title of the current track."""
        return self._track.title

    @property
    @override
    def media_artist(self) -> str | None:
        """Return the artist of the current track."""
        return self._track.artist

    @property
    @override
    def media_album_name(self) -> str | None:
        """Return the album of the current track."""
        return self._track.album

    @property
    @override
    def media_image_url(self) -> str | None:
        """Return the artwork of the current track."""
        return self._track.artwork_url

    @property
    @override
    def media_duration(self) -> int | None:
        """Return the duration of the current track, in seconds."""
        duration = self._track.duration_ms
        return duration // 1000 if duration is not None else None

    @property
    @override
    def app_name(self) -> str | None:
        """Return the app that is casting to the hub."""
        return self._track.app

    @handle_errors
    @override
    async def async_select_source(self, source: str) -> None:
        """Select a source by the index the hub gave it."""
        for candidate in self.snapshot.sources:
            if _source_key(candidate.name) == source:
                await self._client.async_select_source(candidate.index)
                return
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_source",
            translation_placeholders={"source": source},
        )

    @handle_errors
    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume, which cancels a simulated mute."""
        await self._client.async_set_volume(round(volume * 100))
        if self._muted_volume is not None:
            # Set to zero, where a muted hub already is, so nothing was pushed.
            self._muted_volume = None
            self.async_write_ha_state()

    @handle_errors
    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Mute by setting the volume to zero, or restore the saved volume."""
        if mute:
            if self.is_volume_muted:
                # Zeroing a hub muted by its remote would leave it silent after
                # the remote unmutes it.
                return
            if (volume := self.snapshot.volume) is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="volume_unknown"
                )
            await self._client.async_set_volume(0)
            # Not recorded if the volume changed again in the meantime.
            if self.snapshot.volume == 0:
                self._muted_volume = volume
            # Written here: a hub already at zero pushes nothing.
            self.async_write_ha_state()
            return
        if self._restored_muted_volume is not None:
            # A restored mute waits for the hub's first volume report.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="volume_unknown"
            )
        if (restore := self._muted_volume) is None:
            # Not muted by us. A hub muted by its remote or the vendor's app
            # stays muted: an error here would stop a scene halfway.
            return
        if self.snapshot.muted:
            # Also muted by the remote or the vendor's app: no command clears it.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="muted_by_device"
            )
        await self._client.async_set_volume(restore)
        self._muted_volume = None
        self.async_write_ha_state()

    @handle_errors
    @override
    async def async_media_play(self) -> None:
        """Start playback."""
        await self._client.async_media_play()

    @handle_errors
    @override
    async def async_media_pause(self) -> None:
        """Pause playback."""
        await self._client.async_media_pause()

    @handle_errors
    @override
    async def async_media_stop(self) -> None:
        """Stop playback."""
        await self._client.async_media_stop()

    @handle_errors
    @override
    async def async_media_next_track(self) -> None:
        """Skip to the next track."""
        await self._client.async_media_next_track()

    @handle_errors
    @override
    async def async_media_previous_track(self) -> None:
        """Go back to the previous track."""
        await self._client.async_media_previous_track()
