"""Media player platform for NAD Infrared integration."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any, override

from infrared_protocols.codes.nad.amplifier import (
    NAD_AMPLIFIER_ADDRESS,
    NADAmplifierCode,
)
from infrared_protocols.codes.nad.cd import NAD_CD_ADDRESS, NADCDCode
from infrared_protocols.codes.nad.tape import NAD_TAPE_ADDRESS, NADTapeCode
from infrared_protocols.commands.nec import NECCommand

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DOMAIN,
    NADDeviceType,
)
from .entity import NadIrEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

SOURCE_TO_CODE: dict[str, NADAmplifierCode] = {
    "input_1": NADAmplifierCode.INPUT_1,
    "input_2": NADAmplifierCode.INPUT_2,
    "input_3": NADAmplifierCode.INPUT_3,
    "input_4": NADAmplifierCode.INPUT_4,
    "input_5": NADAmplifierCode.INPUT_5,
    "input_6": NADAmplifierCode.INPUT_6,
    "input_7": NADAmplifierCode.INPUT_7,
    "front": NADAmplifierCode.FRONT,
    "mp": NADAmplifierCode.MP,
    "tuner": NADAmplifierCode.TUNER,
}

SOUND_MODE_TO_CODE: dict[str, NADAmplifierCode] = {
    "pliix_movie": NADAmplifierCode.PLIIX_MOVIE,
    "pliix_music": NADAmplifierCode.PLIIX_MUSIC,
    "dolby_surround_ex": NADAmplifierCode.DOLBY_SURROUND_EX,
    "neo6_cinema": NADAmplifierCode.NEO6_CINEMA,
    "neo6_music": NADAmplifierCode.NEO6_MUSIC,
    "matrix_7_1": NADAmplifierCode.MATRIX_7_1,
    "ears": NADAmplifierCode.EARS,
    "enhanced_stereo": NADAmplifierCode.ENHANCED_STEREO_1,
    "stereo_downmix": NADAmplifierCode.STEREO_DOWNMIX,
    "direct": NADAmplifierCode.DIRECT,
    "bypass": NADAmplifierCode.BYPASS,
}

CODE_TO_SOURCE: dict[NADAmplifierCode, str] = {
    code: source for source, code in SOURCE_TO_CODE.items()
}

CODE_TO_SOUND_MODE: dict[NADAmplifierCode, str] = {
    code: sound_mode for sound_mode, code in SOUND_MODE_TO_CODE.items()
}

CD_CODE_TO_STATE: dict[NADCDCode, MediaPlayerState] = {
    NADCDCode.PLAY: MediaPlayerState.PLAYING,
    NADCDCode.PAUSE: MediaPlayerState.PAUSED,
    NADCDCode.STOP: MediaPlayerState.IDLE,
}

TAPE_CODE_TO_STATE: dict[NADTapeCode, MediaPlayerState] = {
    NADTapeCode.DECK_B_PLAY: MediaPlayerState.PLAYING,
    NADTapeCode.DECK_B_REVERSE_PLAY: MediaPlayerState.PLAYING,
    NADTapeCode.DECK_B_PAUSE: MediaPlayerState.PAUSED,
    NADTapeCode.DECK_B_STOP: MediaPlayerState.IDLE,
}


def _decode_nad_code[CodeT: (NADAmplifierCode, NADCDCode, NADTapeCode)](
    signal: InfraredReceivedSignal, address: int, code_type: type[CodeT]
) -> CodeT | None:
    """Return the code of a received signal, if it is one of the given code type.

    NAD components share one IR address, so the command tells them apart.
    """
    nec_command = NECCommand.from_raw_timings(signal.timings)
    if nec_command is None or nec_command.address != address:
        return None
    try:
        code = code_type(nec_command.command)
    except ValueError:
        return None
    _LOGGER.debug("Received NAD infrared command: %s", code.name)
    return code


@dataclass
class _NadAmplifierExtraData(ExtraStoredData):
    """Persisted assumed-state data for a NAD amplifier or receiver.

    Stored separately from the entity state because while the device is
    OFF, ``MediaPlayerEntity.state_attributes`` strips ``source`` and
    ``sound_mode``, so a restart in the OFF state would otherwise lose them.
    The power state is stored too, because the entity state is saved as
    unavailable when the emitter is unavailable at shutdown.
    """

    power_state: MediaPlayerState | None
    source: str | None
    sound_mode: str | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Serialize for the restore-state store."""
        return {
            "power_state": self.power_state,
            "source": self.source,
            "sound_mode": self.sound_mode,
        }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up NAD Infrared media player from config entry."""
    if (classes := MEDIA_PLAYER_CLASSES.get(entry.data[CONF_DEVICE_TYPE])) is None:
        return
    media_player_class, media_player_with_receiver_class = classes
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            [media_player_with_receiver_class(entry, receiver_entity_id)]
        )
    else:
        async_add_entities([media_player_class(entry)])


class NadIrAmplifierMediaPlayer(NadIrEntity, MediaPlayerEntity, RestoreEntity):
    """NAD Infrared amplifier or receiver media player entity."""

    _attr_name = None
    _attr_assumed_state = True
    _attr_device_class = MediaPlayerDeviceClass.RECEIVER
    _attr_translation_key = "receiver"
    _attr_source_list = list(SOURCE_TO_CODE)
    _attr_sound_mode_list = list(SOUND_MODE_TO_CODE)
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.SELECT_SOUND_MODE
    )

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize NAD Infrared amplifier media player."""
        super().__init__(entry, unique_id_suffix="media_player")

    @property
    @override
    def extra_restore_state_data(self) -> ExtraStoredData:
        """Persist power state, source and sound mode."""
        return _NadAmplifierExtraData(
            power_state=self._attr_state,
            source=self._attr_source,
            sound_mode=self._attr_sound_mode,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Restore last known assumed state, source and sound mode."""
        await super().async_added_to_hass()

        if (extra := await self.async_get_last_extra_data()) is not None:
            data = extra.as_dict()
            if (power_state := data.get("power_state")) in (
                MediaPlayerState.ON,
                MediaPlayerState.OFF,
            ):
                self._attr_state = MediaPlayerState(power_state)
            if (source := data.get("source")) in SOURCE_TO_CODE:
                self._attr_source = source
            if (sound_mode := data.get("sound_mode")) in SOUND_MODE_TO_CODE:
                self._attr_sound_mode = sound_mode

    @override
    async def async_turn_on(self) -> None:
        """Send discrete power-on command."""
        await self._send_nad_command(NADAmplifierCode.ON)
        self._attr_state = MediaPlayerState.ON
        self.async_write_ha_state()

    @override
    async def async_turn_off(self) -> None:
        """Send discrete power-off command."""
        await self._send_nad_command(NADAmplifierCode.OFF)
        self._attr_state = MediaPlayerState.OFF
        self.async_write_ha_state()

    @override
    async def async_volume_up(self) -> None:
        """Send volume up command."""
        await self._send_nad_command(NADAmplifierCode.VOLUME_UP)

    @override
    async def async_volume_down(self) -> None:
        """Send volume down command."""
        await self._send_nad_command(NADAmplifierCode.VOLUME_DOWN)

    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Send mute toggle command.

        NAD amplifiers only have a mute toggle, so the mute state is not tracked.
        """
        await self._send_nad_command(NADAmplifierCode.MUTE)

    @override
    async def async_select_source(self, source: str) -> None:
        """Select an input source."""
        if (code := SOURCE_TO_CODE.get(source)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_source",
                translation_placeholders={
                    "invalid_source": source,
                    "valid_sources": ", ".join(SOURCE_TO_CODE),
                },
            )
        await self._send_nad_command(code)
        self._attr_source = source
        self.async_write_ha_state()

    @override
    async def async_select_sound_mode(self, sound_mode: str) -> None:
        """Select a listening mode."""
        if (code := SOUND_MODE_TO_CODE.get(sound_mode)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_sound_mode",
                translation_placeholders={
                    "invalid_sound_mode": sound_mode,
                    "valid_sound_modes": ", ".join(SOUND_MODE_TO_CODE),
                },
            )
        await self._send_nad_command(code)
        self._attr_sound_mode = sound_mode
        self.async_write_ha_state()


class NadIrCDPlayerMediaPlayer(NadIrEntity, MediaPlayerEntity):
    """NAD Infrared CD player media player entity.

    NAD CD player remotes have no discrete power codes, so only playback is
    controlled here.
    """

    _attr_name = None
    _attr_assumed_state = True
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
    )

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize NAD Infrared CD player media player."""
        super().__init__(entry, unique_id_suffix="media_player")

    @override
    async def async_media_play(self) -> None:
        """Send play command."""
        await self._send_nad_command(NADCDCode.PLAY)
        self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    @override
    async def async_media_pause(self) -> None:
        """Send pause command."""
        await self._send_nad_command(NADCDCode.PAUSE)
        self._attr_state = MediaPlayerState.PAUSED
        self.async_write_ha_state()

    @override
    async def async_media_stop(self) -> None:
        """Send stop command."""
        await self._send_nad_command(NADCDCode.STOP)
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()

    @override
    async def async_media_next_track(self) -> None:
        """Send skip forward command."""
        await self._send_nad_command(NADCDCode.SKIP_FORWARD)

    @override
    async def async_media_previous_track(self) -> None:
        """Send skip back command."""
        await self._send_nad_command(NADCDCode.SKIP_BACK)


class NadIrCassetteDeckMediaPlayer(NadIrEntity, MediaPlayerEntity):
    """NAD Infrared cassette deck media player entity.

    Controls deck B, which is also the deck single-cassette decks respond to.
    Fast forward, rewind, reverse play and recording have no media player
    equivalent.
    """

    _attr_name = None
    _attr_assumed_state = True
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
    )

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize NAD Infrared cassette deck media player."""
        super().__init__(entry, unique_id_suffix="media_player")

    @override
    async def async_media_play(self) -> None:
        """Send play command."""
        await self._send_nad_command(NADTapeCode.DECK_B_PLAY)
        self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    @override
    async def async_media_pause(self) -> None:
        """Send pause command."""
        await self._send_nad_command(NADTapeCode.DECK_B_PAUSE)
        self._attr_state = MediaPlayerState.PAUSED
        self.async_write_ha_state()

    @override
    async def async_media_stop(self) -> None:
        """Send stop command."""
        await self._send_nad_command(NADTapeCode.DECK_B_STOP)
        self._attr_state = MediaPlayerState.IDLE
        self.async_write_ha_state()


class NadIrAmplifierMediaPlayerWithReceiver(
    NadIrAmplifierMediaPlayer, InfraredReceiverConsumerEntity
):
    """NAD Infrared amplifier or receiver media player that follows its remote."""

    def __init__(self, entry: ConfigEntry, receiver_entity_id: str) -> None:
        """Initialize NAD Infrared amplifier media player with a receiver."""
        super().__init__(entry)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update the assumed state from a command sent by the device's remote."""
        if (
            code := _decode_nad_code(signal, NAD_AMPLIFIER_ADDRESS, NADAmplifierCode)
        ) is None:
            return False

        if code is NADAmplifierCode.ON or (
            code is NADAmplifierCode.POWER_TOGGLE
            and self._attr_state is MediaPlayerState.OFF
        ):
            self._attr_state = MediaPlayerState.ON
        elif code is NADAmplifierCode.OFF or (
            code is NADAmplifierCode.POWER_TOGGLE
            and self._attr_state is MediaPlayerState.ON
        ):
            self._attr_state = MediaPlayerState.OFF
        elif (source := CODE_TO_SOURCE.get(code)) is not None:
            self._attr_source = source
        elif code in (NADAmplifierCode.SOURCE_UP, NADAmplifierCode.SOURCE_DOWN):
            # These keys step through the inputs, so the new one is unknown.
            self._attr_source = None
        elif (sound_mode := CODE_TO_SOUND_MODE.get(code)) is not None:
            self._attr_sound_mode = sound_mode
        elif code is NADAmplifierCode.SURROUND_MODE:
            # This key steps through the listening modes, so the new one is unknown.
            self._attr_sound_mode = None
        else:
            return True

        self.async_write_ha_state()
        return True


class NadIrCDPlayerMediaPlayerWithReceiver(
    NadIrCDPlayerMediaPlayer, InfraredReceiverConsumerEntity
):
    """NAD Infrared CD player media player that follows its remote."""

    def __init__(self, entry: ConfigEntry, receiver_entity_id: str) -> None:
        """Initialize NAD Infrared CD player media player with a receiver."""
        super().__init__(entry)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update the assumed state from a command sent by the device's remote."""
        if (code := _decode_nad_code(signal, NAD_CD_ADDRESS, NADCDCode)) is None:
            return False

        if (state := CD_CODE_TO_STATE.get(code)) is not None:
            self._attr_state = state
            self.async_write_ha_state()
        return True


class NadIrCassetteDeckMediaPlayerWithReceiver(
    NadIrCassetteDeckMediaPlayer, InfraredReceiverConsumerEntity
):
    """NAD Infrared cassette deck media player that follows its remote."""

    def __init__(self, entry: ConfigEntry, receiver_entity_id: str) -> None:
        """Initialize NAD Infrared cassette deck media player with a receiver."""
        super().__init__(entry)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update the assumed state from a command sent by the device's remote."""
        if (code := _decode_nad_code(signal, NAD_TAPE_ADDRESS, NADTapeCode)) is None:
            return False

        # Only deck B is tracked, as the media player only controls deck B.
        if (state := TAPE_CODE_TO_STATE.get(code)) is not None:
            self._attr_state = state
            self.async_write_ha_state()
        return True


# The media player of each device type, without and with an infrared receiver.
# A tuner has no media player.
MEDIA_PLAYER_CLASSES: dict[
    NADDeviceType,
    tuple[
        Callable[[ConfigEntry], MediaPlayerEntity],
        Callable[[ConfigEntry, str], MediaPlayerEntity],
    ],
] = {
    NADDeviceType.RECEIVER: (
        NadIrAmplifierMediaPlayer,
        NadIrAmplifierMediaPlayerWithReceiver,
    ),
    NADDeviceType.AMPLIFIER: (
        NadIrAmplifierMediaPlayer,
        NadIrAmplifierMediaPlayerWithReceiver,
    ),
    NADDeviceType.CD_PLAYER: (
        NadIrCDPlayerMediaPlayer,
        NadIrCDPlayerMediaPlayerWithReceiver,
    ),
    NADDeviceType.CASSETTE_DECK: (
        NadIrCassetteDeckMediaPlayer,
        NadIrCassetteDeckMediaPlayerWithReceiver,
    ),
}
