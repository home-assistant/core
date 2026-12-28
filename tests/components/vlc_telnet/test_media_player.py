"""Test the VLC media player Telnet integration."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock

from aiovlc.exceptions import CommandError, ConnectError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    SCAN_INTERVAL,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

ENTITY_ID = "media_player.vlc_telnet"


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
