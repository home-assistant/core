"""Test the VLC media player Telnet integration."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock, call

from aiovlc.exceptions import CommandError, ConnectError
from aiovlc.model.command import VolumeOutput
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    SCAN_INTERVAL,
    MediaPlayerEnqueue,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

ENTITY_ID = "media_player.vlc_telnet"
MEDIA_ATTRIBUTES = (
    MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID,
    MediaPlayerEntityStateAttribute.MEDIA_DURATION,
    MediaPlayerEntityStateAttribute.MEDIA_POSITION,
    MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT,
)


@pytest.mark.parametrize(
    ("service", "service_data", "vlc_method"),
    [
        pytest.param(
            MediaPlayerService.MEDIA_SEEK,
            {MediaPlayerServiceArgument.SEEK_POSITION: 100.0},
            "seek",
            id="media_seek",
        ),
        pytest.param(
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            "set_volume",
            id="volume_mute",
        ),
        pytest.param(
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
            "set_volume",
            id="volume_set",
        ),
        pytest.param(
            MediaPlayerService.VOLUME_UP,
            {},
            "volup",
            id="volume_up",
        ),
        pytest.param(
            MediaPlayerService.VOLUME_DOWN,
            {},
            "voldown",
            id="volume_down",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PLAY,
            {},
            "status",
            id="media_play",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PAUSE,
            {},
            "status",
            id="media_pause",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_STOP,
            {},
            "stop",
            id="media_stop",
        ),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "test.mp3",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            },
            "add",
            id="play_media",
        ),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "test.mp3",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
            },
            "enqueue",
            id="play_media_enqueue_add",
        ),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "test.mp3",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.REPLACE,
            },
            "clear",
            id="play_media_enqueue_replace",
        ),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "test.mp3",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.REPLACE,
            },
            "add",
            id="play_media_enqueue_replace_add_fails",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            "prev",
            id="media_previous_track",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {},
            "next",
            id="media_next_track",
        ),
        pytest.param(
            MediaPlayerService.CLEAR_PLAYLIST,
            {},
            "clear",
            id="clear_playlist",
        ),
        pytest.param(
            MediaPlayerService.SHUFFLE_SET,
            {MediaPlayerServiceArgument.SHUFFLE: True},
            "random",
            id="shuffle_set",
        ),
    ],
)
@pytest.mark.parametrize(
    ("error_class", "translation_key"),
    [
        pytest.param(CommandError, "command_error", id="command_error"),
        pytest.param(ConnectError, "connect_error", id="connect_error"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_action_handler_raises_homeassistant_error(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    service: str,
    service_data: dict,
    vlc_method: str,
    error_class: type[Exception],
    translation_key: str,
) -> None:
    """Test that action handlers raise HomeAssistantError on VLC errors."""
    getattr(vlc_mock, vlc_method).side_effect = error_class("test error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key


@pytest.mark.parametrize(
    ("service", "vlc_method", "audio_volume", "volume_level"),
    [
        pytest.param(MediaPlayerService.VOLUME_UP, "volup", 151, 0.302, id="up"),
        pytest.param(MediaPlayerService.VOLUME_DOWN, "voldown", 49, 0.098, id="down"),
        pytest.param(MediaPlayerService.VOLUME_UP, "volup", 512, 1, id="up_above_max"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_volume_step(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    service: str,
    vlc_method: str,
    audio_volume: int,
    volume_level: float,
) -> None:
    """Test volume up and down with VLC volume steps."""
    getattr(vlc_mock, vlc_method).return_value = VolumeOutput(audio_volume=audio_volume)
    # Fail the poll after the action, so the state comes from the action.
    vlc_mock.status.side_effect = CommandError("test error")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    getattr(vlc_mock, vlc_method).assert_awaited_once_with(4)
    vlc_mock.set_volume.assert_not_awaited()
    state = hass.states.get(ENTITY_ID)
    assert state
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL]
        == volume_level
    )


@pytest.mark.parametrize(
    ("service", "vlc_method"),
    [
        pytest.param(MediaPlayerService.VOLUME_UP, "volup", id="up"),
        pytest.param(MediaPlayerService.VOLUME_DOWN, "voldown", id="down"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_volume_step_clears_mute(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    service: str,
    vlc_method: str,
) -> None:
    """Test that a volume step to an audible volume clears the mute state."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is True

    getattr(vlc_mock, vlc_method).return_value = VolumeOutput(audio_volume=51)
    # Fail the poll after the action, so the state comes from the action.
    vlc_mock.status.side_effect = CommandError("test error")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    getattr(vlc_mock, vlc_method).assert_awaited_once_with(4)
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is False
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.102


@pytest.mark.usefixtures("setup_integration")
async def test_update_volume_above_max(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a VLC volume above the maximum gives volume level 1."""
    vlc_mock.status.return_value.audio_volume = 512

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 1


@pytest.mark.parametrize(
    ("enqueue_data", "expected_calls", "expected_state"),
    [
        pytest.param(
            {},
            [call.add("http://example.com/test.mp3")],
            "playing",
            id="no_enqueue",
        ),
        pytest.param(
            {MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.PLAY},
            [call.add("http://example.com/test.mp3")],
            "playing",
            id="play",
        ),
        pytest.param(
            {MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD},
            [call.enqueue("http://example.com/test.mp3")],
            "idle",
            id="add",
        ),
        pytest.param(
            {MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.REPLACE},
            [call.clear(), call.add("http://example.com/test.mp3")],
            "playing",
            id="replace",
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_play_media_enqueue(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    enqueue_data: dict[str, MediaPlayerEnqueue],
    expected_calls: list,
    expected_state: str,
) -> None:
    """Test play_media sends the VLC commands for each enqueue value."""
    playlist_mock = MagicMock()
    playlist_mock.attach_mock(vlc_mock.add, "add")
    playlist_mock.attach_mock(vlc_mock.clear, "clear")
    playlist_mock.attach_mock(vlc_mock.enqueue, "enqueue")
    service_data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "http://example.com/test.mp3",
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
        **enqueue_data,
    }
    # Fail the poll after the action, so the state is the one the action set.
    vlc_mock.status.side_effect = CommandError("test error")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        service_data,
        blocking=True,
    )

    assert playlist_mock.mock_calls == expected_calls
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state


@pytest.mark.usefixtures("setup_integration")
async def test_play_media_enqueue_next_not_supported(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
) -> None:
    """Test play_media with enqueue next raises and sends no VLC command."""
    vlc_mock.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                    "http://example.com/test.mp3"
                ),
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.NEXT,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "enqueue_next_not_supported"
    assert vlc_mock.mock_calls == []


@pytest.mark.parametrize(
    ("error_class", "expected_state", "expected_log"),
    [
        pytest.param(
            CommandError, "idle", "Command error: test error", id="command_error"
        ),
        pytest.param(
            ConnectError,
            STATE_UNAVAILABLE,
            "Connection error: test error",
            id="connect_error",
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_update_logs_error_instead_of_raising(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error_class: type[Exception],
    expected_state: str,
    expected_log: str,
) -> None:
    """Test that async_update logs VLC errors instead of raising."""
    vlc_mock.status.side_effect = error_class("test error")

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state
    assert expected_log in caplog.text


@pytest.mark.usefixtures("setup_integration")
async def test_update_logs_lasting_command_error_once(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that async_update logs a lasting command error only once."""

    async def poll() -> None:
        freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    def command_error_records(level: int) -> int:
        return sum(
            record.levelno == level
            and record.getMessage() == "Command error: test error"
            for record in caplog.records
        )

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.vlc_telnet")
    vlc_mock.status.side_effect = CommandError("test error")

    for _ in range(3):
        await poll()

    assert command_error_records(logging.ERROR) == 1
    assert command_error_records(logging.DEBUG) == 2
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "idle"

    vlc_mock.status.side_effect = None
    await poll()

    assert command_error_records(logging.ERROR) == 1

    vlc_mock.status.side_effect = CommandError("test error")
    await poll()

    assert command_error_records(logging.ERROR) == 2


@pytest.mark.usefixtures("setup_integration")
async def test_update_keeps_command_error_logged_while_unavailable(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a failed reconnect does not log a lasting command error again."""

    async def poll() -> None:
        freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    def command_error_records() -> int:
        return sum(
            record.levelno == logging.ERROR
            and record.getMessage() == "Command error: test error"
            for record in caplog.records
        )

    vlc_mock.status.side_effect = CommandError("test error")
    await poll()

    assert command_error_records() == 1

    vlc_mock.status.side_effect = ConnectError("test error")
    await poll()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE

    vlc_mock.connect.side_effect = ConnectError("test error")
    await poll()

    vlc_mock.connect.side_effect = None
    vlc_mock.host = "1.1.1.1"
    vlc_mock.status.side_effect = CommandError("test error")
    await poll()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "idle"
    assert command_error_records() == 1


@pytest.mark.parametrize(
    ("input_loc", "expected_content_id"),
    [
        pytest.param(
            "file:///tmp/w/c.wav",
            "file:///tmp/w/c.wav",
            id="file",
        ),
        pytest.param(
            "http://example.local:8123/api/tts_proxy/abc.mp3?authSig=secret",
            "http://example.local:8123/api/tts_proxy/abc.mp3",
            id="auth_signature",
        ),
        pytest.param(
            "http://example.local:8123/abc.mp3?test=1&authSig=secret",
            "http://example.local:8123/abc.mp3?test=1",
            id="auth_signature_last",
        ),
        pytest.param(
            "http://example.local:8123/abc.mp3?authSig=secret&test=1",
            "http://example.local:8123/abc.mp3?test=1",
            id="auth_signature_first",
        ),
        pytest.param(
            "http://example.local:8123/abc.mp3?a=1&authSig=secret&b=2",
            "http://example.local:8123/abc.mp3?a=1&b=2",
            id="auth_signature_middle",
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_update_sets_media_content_id(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    input_loc: str,
    expected_content_id: str,
) -> None:
    """Test that async_update sets the media content id while playing."""
    vlc_mock.status.return_value.state = "playing"
    vlc_mock.status.return_value.input_loc = input_loc

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "playing"
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID]
        == expected_content_id
    )


@pytest.mark.parametrize(
    ("filename", "expected_title"),
    [
        pytest.param("c.wav", "c.wav", id="file"),
        pytest.param("abc.mp3?authSig=secret", "abc.mp3", id="auth_signature"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_update_falls_back_to_filename_for_title(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    filename: str,
    expected_title: str,
) -> None:
    """Test that async_update uses the filename when the media has no title."""
    vlc_mock.status.return_value.state = "playing"
    vlc_mock.info.return_value.data = {"data": {"filename": filename}}

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE] == expected_title
    )


@pytest.mark.usefixtures("setup_integration")
async def test_update_clears_media_attributes_when_idle(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that async_update clears the media attributes when VLC stops."""

    async def poll() -> None:
        freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    vlc_mock.status.return_value.state = "playing"
    vlc_mock.status.return_value.input_loc = "file:///tmp/w/c.wav"
    vlc_mock.get_length.return_value.length = 120
    vlc_mock.get_time.return_value.time = 30
    await poll()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "playing"
    for attribute in MEDIA_ATTRIBUTES:
        assert attribute in state.attributes

    vlc_mock.status.return_value.state = "stopped"
    vlc_mock.status.return_value.input_loc = None
    await poll()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "idle"
    for attribute in MEDIA_ATTRIBUTES:
        assert attribute not in state.attributes


@pytest.fixture
async def playing(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    setup_integration: None,
) -> None:
    """Poll a player that plays an item and has all media attributes."""
    vlc_mock.host = "1.1.1.1"
    vlc_mock.status.return_value.state = "playing"
    vlc_mock.status.return_value.input_loc = "file:///tmp/w/c.wav"
    vlc_mock.get_length.return_value.length = 120
    vlc_mock.get_time.return_value.time = 30

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "playing"
    for attribute in MEDIA_ATTRIBUTES:
        assert attribute in state.attributes


@pytest.mark.usefixtures("playing")
async def test_stop_clears_media_attributes_when_status_fails(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
) -> None:
    """Test that a stop clears the media attributes without a status."""
    vlc_mock.status.side_effect = CommandError("test error")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_STOP,
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "idle"
    for attribute in MEDIA_ATTRIBUTES:
        assert attribute not in state.attributes


@pytest.mark.usefixtures("playing")
async def test_reconnect_clears_media_attributes_when_status_fails(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a reconnect clears the media attributes without a status."""
    for error in (ConnectError("test error"), CommandError("test error")):
        vlc_mock.status.side_effect = error
        freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "idle"
    for attribute in MEDIA_ATTRIBUTES:
        assert attribute not in state.attributes
