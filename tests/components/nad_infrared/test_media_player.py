"""Tests for the NAD Infrared media player platform."""

from infrared_protocols.codes.nad.amplifier import NADAmplifierCode
from infrared_protocols.codes.nad.cd import NADCDCode
from infrared_protocols.codes.nad.tape import NADTapeCode
from infrared_protocols.commands.nec import NECCommand
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from pytest_homeassistant.components.common import (
    assert_availability_follows_source_entity,
)
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.components.nad_infrared.const import NADDeviceType
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import MOCK_INFRARED_EMITTER_ENTITY_ID, MOCK_INFRARED_RECEIVER_ENTITY_ID

MEDIA_PLAYER_ENTITY_ID = "media_player.nad_receiver"
CD_PLAYER_ENTITY_ID = "media_player.nad_cd_player"
CASSETTE_DECK_ENTITY_ID = "media_player.nad_cassette_deck"


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return [Platform.MEDIA_PLAYER]


@pytest.mark.parametrize(
    "device_type",
    [
        NADDeviceType.RECEIVER,
        NADDeviceType.AMPLIFIER,
        NADDeviceType.CD_PLAYER,
        NADDeviceType.CASSETTE_DECK,
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the media player entity is created with correct attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "service_data", "expected_code"),
    [
        (MediaPlayerService.TURN_ON, {}, NADAmplifierCode.ON),
        (MediaPlayerService.TURN_OFF, {}, NADAmplifierCode.OFF),
        (MediaPlayerService.VOLUME_UP, {}, NADAmplifierCode.VOLUME_UP),
        (MediaPlayerService.VOLUME_DOWN, {}, NADAmplifierCode.VOLUME_DOWN),
        (
            MediaPlayerService.VOLUME_MUTE,
            {"is_volume_muted": True},
            NADAmplifierCode.MUTE,
        ),
        (
            MediaPlayerService.VOLUME_MUTE,
            {"is_volume_muted": False},
            NADAmplifierCode.MUTE,
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_media_player_action_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    service: str,
    service_data: dict[str, bool],
    expected_code: NADAmplifierCode,
) -> None:
    """Test each media player action sends the correct IR code."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID, **service_data},
        blocking=True,
    )

    assert mock_infrared_emitter_entity.send_command_calls == [expected_code]


@pytest.mark.parametrize(
    ("source", "expected_code"),
    [
        ("input_1", NADAmplifierCode.INPUT_1),
        ("input_4", NADAmplifierCode.INPUT_4),
        ("input_7", NADAmplifierCode.INPUT_7),
        ("front", NADAmplifierCode.FRONT),
        ("mp", NADAmplifierCode.MP),
        ("tuner", NADAmplifierCode.TUNER),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_media_player_select_source(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    source: str,
    expected_code: NADAmplifierCode,
) -> None:
    """Test selecting a source sends the correct IR code and updates state."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID,
            MediaPlayerServiceArgument.SOURCE: source,
        },
        blocking=True,
    )

    assert mock_infrared_emitter_entity.send_command_calls == [expected_code]

    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == source
    assert state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "input_1",
        "input_2",
        "input_3",
        "input_4",
        "input_5",
        "input_6",
        "input_7",
        "front",
        "mp",
        "tuner",
    ]


@pytest.mark.usefixtures("init_integration")
async def test_turn_on_off_update_assumed_state(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Turn-off and turn-on update the assumed state."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID},
        blocking=True,
    )
    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == MediaPlayerState.OFF

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID},
        blocking=True,
    )
    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == MediaPlayerState.ON

    assert mock_infrared_emitter_entity.send_command_calls == [
        NADAmplifierCode.OFF,
        NADAmplifierCode.ON,
    ]


@pytest.mark.usefixtures("init_integration")
async def test_media_player_availability_follows_ir_entity(
    hass: HomeAssistant,
) -> None:
    """Test media player becomes unavailable when IR entity is unavailable."""
    await assert_availability_follows_source_entity(
        hass, MEDIA_PLAYER_ENTITY_ID, [MOCK_INFRARED_EMITTER_ENTITY_ID]
    )


@pytest.mark.parametrize(
    "restored_state",
    [MediaPlayerState.ON, MediaPlayerState.OFF],
)
@pytest.mark.usefixtures("mock_infrared_emitter_entity", "mock_nad_to_command")
async def test_restores_state_source_and_sound_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    restored_state: MediaPlayerState,
) -> None:
    """State, source and sound mode survive a restart, even when OFF."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(MEDIA_PLAYER_ENTITY_ID, restored_state),
                {
                    "power_state": restored_state,
                    "source": "input_3",
                    "sound_mode": "neo6_cinema",
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == restored_state

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID},
        blocking=True,
    )
    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "input_3"
    assert state.attributes[MediaPlayerEntityStateAttribute.SOUND_MODE] == "neo6_cinema"


@pytest.mark.usefixtures("init_integration")
async def test_initial_state_unknown_when_no_restore(hass: HomeAssistant) -> None:
    """With no previous state to restore, the entity reports unknown."""
    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get(MediaPlayerEntityStateAttribute.INPUT_SOURCE) is None


@pytest.mark.parametrize("device_type", [NADDeviceType.AMPLIFIER], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_amplifier_media_player_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """The amplifier media player sends the same codes as the receiver."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: "media_player.nad_amplifier"},
        blocking=True,
    )

    assert mock_infrared_emitter_entity.send_command_calls == [NADAmplifierCode.ON]


@pytest.mark.usefixtures("init_integration")
async def test_select_invalid_source(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Selecting an unknown source raises a validation error and sends nothing."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "input_8",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "invalid_source"
    assert exc_info.value.translation_placeholders == {
        "invalid_source": "input_8",
        "valid_sources": (
            "input_1, input_2, input_3, input_4, input_5, input_6, input_7, "
            "front, mp, tuner"
        ),
    }
    assert mock_infrared_emitter_entity.send_command_calls == []


@pytest.mark.parametrize(
    ("sound_mode", "expected_code"),
    [
        ("pliix_movie", NADAmplifierCode.PLIIX_MOVIE),
        ("pliix_music", NADAmplifierCode.PLIIX_MUSIC),
        ("dolby_surround_ex", NADAmplifierCode.DOLBY_SURROUND_EX),
        ("neo6_cinema", NADAmplifierCode.NEO6_CINEMA),
        ("neo6_music", NADAmplifierCode.NEO6_MUSIC),
        ("ears", NADAmplifierCode.EARS),
        ("enhanced_stereo", NADAmplifierCode.ENHANCED_STEREO_1),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_select_sound_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    sound_mode: str,
    expected_code: NADAmplifierCode,
) -> None:
    """Selecting a sound mode sends its code and updates the assumed state."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOUND_MODE,
        {
            TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID,
            MediaPlayerServiceArgument.SOUND_MODE: sound_mode,
        },
        blocking=True,
    )

    assert mock_infrared_emitter_entity.send_command_calls == [expected_code]
    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.attributes[MediaPlayerEntityStateAttribute.SOUND_MODE] == sound_mode
    assert state.attributes[MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST] == [
        "pliix_movie",
        "pliix_music",
        "dolby_surround_ex",
        "neo6_cinema",
        "neo6_music",
        "matrix_7_1",
        "ears",
        "enhanced_stereo",
        "stereo_downmix",
        "direct",
        "bypass",
    ]


@pytest.mark.usefixtures("init_integration")
async def test_select_invalid_sound_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Selecting an unknown sound mode raises a validation error and sends nothing."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOUND_MODE,
            {
                TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID,
                MediaPlayerServiceArgument.SOUND_MODE: "dolby_atmos",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "invalid_sound_mode"
    assert exc_info.value.translation_placeholders["invalid_sound_mode"] == (
        "dolby_atmos"
    )
    assert mock_infrared_emitter_entity.send_command_calls == []


@pytest.mark.usefixtures("mock_infrared_emitter_entity", "mock_nad_to_command")
async def test_restores_power_state_after_emitter_outage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The power state survives a restart while the emitter was unavailable."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(MEDIA_PLAYER_ENTITY_ID, STATE_UNAVAILABLE),
                {
                    "power_state": MediaPlayerState.ON,
                    "source": None,
                    "sound_mode": None,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == MediaPlayerState.ON


async def test_turn_on_sends_nad_nec_frame(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Turning on sends a real NEC frame on NAD's 877C address.

    The expected frame is built explicitly, so a wrong address or byte order in
    the codes is caught as well.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: MEDIA_PLAYER_ENTITY_ID},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == NECCommand(address=0x7C87, command=0x25).get_raw_timings()


@pytest.mark.parametrize(
    ("service", "expected_code", "expected_state"),
    [
        (MediaPlayerService.MEDIA_PLAY, NADCDCode.PLAY, MediaPlayerState.PLAYING),
        (MediaPlayerService.MEDIA_PAUSE, NADCDCode.PAUSE, MediaPlayerState.PAUSED),
        (MediaPlayerService.MEDIA_STOP, NADCDCode.STOP, MediaPlayerState.IDLE),
        (MediaPlayerService.MEDIA_NEXT_TRACK, NADCDCode.SKIP_FORWARD, STATE_UNKNOWN),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, NADCDCode.SKIP_BACK, STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("device_type", [NADDeviceType.CD_PLAYER], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_cd_player_action_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    service: str,
    expected_code: NADCDCode,
    expected_state: str,
) -> None:
    """Test each CD player action sends the correct IR code and sets the state."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: CD_PLAYER_ENTITY_ID},
        blocking=True,
    )

    assert mock_infrared_emitter_entity.send_command_calls == [expected_code]
    state = hass.states.get(CD_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("service", "expected_code", "expected_state"),
    [
        (
            MediaPlayerService.MEDIA_PLAY,
            NADTapeCode.DECK_B_PLAY,
            MediaPlayerState.PLAYING,
        ),
        (
            MediaPlayerService.MEDIA_PAUSE,
            NADTapeCode.DECK_B_PAUSE,
            MediaPlayerState.PAUSED,
        ),
        (MediaPlayerService.MEDIA_STOP, NADTapeCode.DECK_B_STOP, MediaPlayerState.IDLE),
    ],
)
@pytest.mark.parametrize("device_type", [NADDeviceType.CASSETTE_DECK], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_cassette_deck_action_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    service: str,
    expected_code: NADTapeCode,
    expected_state: str,
) -> None:
    """Test each cassette deck action sends the correct IR code and sets the state."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: CASSETTE_DECK_ENTITY_ID},
        blocking=True,
    )

    assert mock_infrared_emitter_entity.send_command_calls == [expected_code]
    state = hass.states.get(CASSETTE_DECK_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize("device_type", [NADDeviceType.TUNER], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_no_media_player_for_tuner(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A tuner only gets buttons, not a media player."""
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )


RECEIVED_AT = "2026-01-01T12:00:00.000+00:00"


def _receive(receiver: MockInfraredReceiverEntity, command: int) -> None:
    """Feed a NEC frame from the device's own remote into the receiver."""
    receiver._handle_received_signal(
        InfraredReceivedSignal(
            timings=NECCommand(address=0x7C87, command=command).get_raw_timings()
        )
    )


def _assert_receiver_state(hass: HomeAssistant, expected_state: str) -> None:
    """Assert whether the receiver recognized the last signal."""
    receiver_state = hass.states.get(MOCK_INFRARED_RECEIVER_ENTITY_ID)
    assert receiver_state is not None
    assert receiver_state.state == expected_state


@pytest.mark.parametrize(
    ("initial_state", "code", "expected_state"),
    [
        pytest.param(MediaPlayerState.OFF, NADAmplifierCode.ON, "on", id="on"),
        pytest.param(MediaPlayerState.ON, NADAmplifierCode.OFF, "off", id="off"),
        pytest.param(
            MediaPlayerState.OFF, NADAmplifierCode.POWER_TOGGLE, "on", id="toggle_on"
        ),
        pytest.param(
            MediaPlayerState.ON, NADAmplifierCode.POWER_TOGGLE, "off", id="toggle_off"
        ),
    ],
)
@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("mock_infrared_emitter_entity", "mock_nad_to_command")
async def test_receiver_power_codes_update_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    initial_state: MediaPlayerState,
    code: NADAmplifierCode,
    expected_state: str,
) -> None:
    """Power codes from the device's own remote update the assumed power state."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(MEDIA_PLAYER_ENTITY_ID, initial_state),
                {"power_state": initial_state, "source": None, "sound_mode": None},
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    _receive(mock_infrared_receiver_entity, code)
    await hass.async_block_till_done()

    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    _assert_receiver_state(hass, RECEIVED_AT)


@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("init_integration")
async def test_receiver_power_toggle_ignored_when_state_unknown(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """The power toggle leaves an unknown power state unknown."""
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.POWER_TOGGLE)
    await hass.async_block_till_done()

    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    _assert_receiver_state(hass, RECEIVED_AT)


@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("mock_infrared_emitter_entity", "mock_nad_to_command")
async def test_receiver_source_and_sound_mode_codes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Source and listening mode codes from the remote update the assumed state."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(MEDIA_PLAYER_ENTITY_ID, MediaPlayerState.ON),
                {
                    "power_state": MediaPlayerState.ON,
                    "source": None,
                    "sound_mode": None,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    def attributes() -> tuple[str | None, str | None]:
        state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
        assert state is not None
        return (
            state.attributes.get(MediaPlayerEntityStateAttribute.INPUT_SOURCE),
            state.attributes.get(MediaPlayerEntityStateAttribute.SOUND_MODE),
        )

    _receive(mock_infrared_receiver_entity, NADAmplifierCode.INPUT_3)
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.NEO6_CINEMA)
    await hass.async_block_till_done()
    assert attributes() == ("input_3", "neo6_cinema")

    # The step keys leave the new input and listening mode unknown.
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.SOURCE_UP)
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.SURROUND_MODE)
    await hass.async_block_till_done()
    assert attributes() == (None, None)

    _receive(mock_infrared_receiver_entity, NADAmplifierCode.TUNER)
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.ENHANCED_STEREO_1)
    await hass.async_block_till_done()
    assert attributes() == ("tuner", "enhanced_stereo")

    # Keys that are not tracked leave the state alone.
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.VOLUME_UP)
    await hass.async_block_till_done()
    assert attributes() == ("tuner", "enhanced_stereo")
    _assert_receiver_state(hass, RECEIVED_AT)


@pytest.mark.parametrize(
    ("device_type", "entity_id", "code", "expected_state"),
    [
        pytest.param(
            NADDeviceType.CD_PLAYER,
            CD_PLAYER_ENTITY_ID,
            NADCDCode.PLAY,
            MediaPlayerState.PLAYING,
            id="cd_play",
        ),
        pytest.param(
            NADDeviceType.CD_PLAYER,
            CD_PLAYER_ENTITY_ID,
            NADCDCode.PAUSE,
            MediaPlayerState.PAUSED,
            id="cd_pause",
        ),
        pytest.param(
            NADDeviceType.CD_PLAYER,
            CD_PLAYER_ENTITY_ID,
            NADCDCode.STOP,
            MediaPlayerState.IDLE,
            id="cd_stop",
        ),
        pytest.param(
            NADDeviceType.CD_PLAYER,
            CD_PLAYER_ENTITY_ID,
            NADCDCode.REPEAT,
            STATE_UNKNOWN,
            id="cd_untracked",
        ),
        pytest.param(
            NADDeviceType.CASSETTE_DECK,
            CASSETTE_DECK_ENTITY_ID,
            NADTapeCode.DECK_B_PLAY,
            MediaPlayerState.PLAYING,
            id="deck_b_play",
        ),
        pytest.param(
            NADDeviceType.CASSETTE_DECK,
            CASSETTE_DECK_ENTITY_ID,
            NADTapeCode.DECK_B_REVERSE_PLAY,
            MediaPlayerState.PLAYING,
            id="deck_b_reverse_play",
        ),
        pytest.param(
            NADDeviceType.CASSETTE_DECK,
            CASSETTE_DECK_ENTITY_ID,
            NADTapeCode.DECK_B_PAUSE,
            MediaPlayerState.PAUSED,
            id="deck_b_pause",
        ),
        pytest.param(
            NADDeviceType.CASSETTE_DECK,
            CASSETTE_DECK_ENTITY_ID,
            NADTapeCode.DECK_B_STOP,
            MediaPlayerState.IDLE,
            id="deck_b_stop",
        ),
        pytest.param(
            NADDeviceType.CASSETTE_DECK,
            CASSETTE_DECK_ENTITY_ID,
            NADTapeCode.DECK_A_PLAY,
            STATE_UNKNOWN,
            id="deck_a_untracked",
        ),
    ],
    indirect=["device_type"],
)
@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("init_integration")
async def test_receiver_playback_codes_update_state(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    entity_id: str,
    code: NADCDCode | NADTapeCode,
    expected_state: str,
) -> None:
    """Playback codes from the remote update the assumed state, and send nothing."""
    _receive(mock_infrared_receiver_entity, code)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_state
    _assert_receiver_state(hass, RECEIVED_AT)
    assert mock_infrared_emitter_entity.send_command_calls == []


@pytest.mark.parametrize(
    "timings",
    [
        pytest.param(
            NECCommand(address=0x3000, command=NADAmplifierCode.ON).get_raw_timings(),
            id="other_address",
        ),
        pytest.param(
            NECCommand(address=0x7C87, command=NADCDCode.PLAY).get_raw_timings(),
            id="other_nad_device",
        ),
        pytest.param([1, 2, 3, 4], id="not_nec"),
    ],
)
@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("init_integration")
async def test_receiver_ignores_other_signals(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    timings: list[int],
) -> None:
    """Signals for other devices leave the state alone and are not recognized."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=timings)
    )
    await hass.async_block_till_done()

    state = hass.states.get(MEDIA_PLAYER_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    _assert_receiver_state(hass, STATE_UNKNOWN)


@pytest.mark.parametrize(
    ("device_type", "entity_id"),
    [
        (NADDeviceType.CD_PLAYER, CD_PLAYER_ENTITY_ID),
        (NADDeviceType.CASSETTE_DECK, CASSETTE_DECK_ENTITY_ID),
    ],
    indirect=["device_type"],
)
@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("init_integration")
async def test_playback_receiver_ignores_amplifier_codes(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    entity_id: str,
) -> None:
    """CD players and cassette decks do not recognize amplifier codes."""
    _receive(mock_infrared_receiver_entity, NADAmplifierCode.ON)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    _assert_receiver_state(hass, STATE_UNKNOWN)


@pytest.mark.parametrize("has_receiver_entity", [True])
@pytest.mark.usefixtures("init_integration")
async def test_media_player_availability_follows_receiver(
    hass: HomeAssistant,
) -> None:
    """With a receiver configured, the media player also follows its availability."""
    await assert_availability_follows_source_entity(
        hass,
        MEDIA_PLAYER_ENTITY_ID,
        [MOCK_INFRARED_EMITTER_ENTITY_ID, MOCK_INFRARED_RECEIVER_ENTITY_ID],
    )
