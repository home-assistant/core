"""Test the VLC media player Telnet integration."""

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock, call, create_autospec, patch

from aiovlc.client import Client
from aiovlc.exceptions import CommandError, ConnectError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    SCAN_INTERVAL,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
    RepeatMode,
)
from homeassistant.components.vlc_telnet.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import ENTRY_CONFIG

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
        pytest.param(
            MediaPlayerService.REPEAT_SET,
            {MediaPlayerServiceArgument.REPEAT: RepeatMode.ONE},
            "repeat",
            id="repeat_set_repeat",
        ),
        pytest.param(
            MediaPlayerService.REPEAT_SET,
            {MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL},
            "loop",
            id="repeat_set_loop",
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


@pytest.mark.parametrize(
    ("repeat", "expected_calls"),
    [
        pytest.param(RepeatMode.OFF, [call.loop("off"), call.repeat("off")], id="off"),
        pytest.param(RepeatMode.ONE, [call.loop("off"), call.repeat("on")], id="one"),
        pytest.param(RepeatMode.ALL, [call.loop("on"), call.repeat("off")], id="all"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_repeat_set(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    repeat: RepeatMode,
    expected_calls: list,
) -> None:
    """Test that repeat_set sends only the VLC loop and repeat commands, in order."""
    vlc_mock.reset_mock()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.REPEAT: repeat},
        blocking=True,
    )

    assert vlc_mock.method_calls == [*expected_calls, call.status(), call.info()]
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == repeat


@pytest.mark.parametrize(
    ("previous", "repeat", "failing_method", "expected"),
    [
        pytest.param(
            RepeatMode.ONE, RepeatMode.ALL, "loop", RepeatMode.ONE, id="one_loop_fails"
        ),
        pytest.param(
            RepeatMode.ONE, RepeatMode.ALL, "repeat", None, id="one_repeat_fails"
        ),
        pytest.param(RepeatMode.OFF, RepeatMode.ALL, "loop", None, id="off_loop_fails"),
        pytest.param(
            RepeatMode.ALL, RepeatMode.ONE, "loop", None, id="all_to_one_loop_fails"
        ),
        pytest.param(
            RepeatMode.ALL, RepeatMode.ONE, "repeat", None, id="all_repeat_fails"
        ),
        pytest.param(
            RepeatMode.ALL, RepeatMode.OFF, "repeat", None, id="all_to_off_repeat_fails"
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_repeat_set_failure_keeps_confirmed_mode(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    previous: RepeatMode,
    repeat: RepeatMode,
    failing_method: str,
    expected: RepeatMode | None,
) -> None:
    """Test that a failed VLC command leaves only the mode VLC has confirmed."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.REPEAT: previous},
        blocking=True,
    )
    getattr(vlc_mock, failing_method).side_effect = CommandError("test error")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.REPEAT: repeat},
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_REPEAT) == expected
    )


@pytest.mark.usefixtures("setup_integration")
async def test_repeat_set_connect_error_makes_unavailable(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
) -> None:
    """Test that a lost connection during repeat_set makes the entity unavailable."""
    vlc_mock.repeat.side_effect = ConnectError("test error")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.REPEAT: RepeatMode.ONE,
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
async def test_reconnect_clears_repeat_mode(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that reconnecting to VLC forgets the repeat mode it confirmed before."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL,
        },
        blocking=True,
    )
    vlc_mock.status.side_effect = ConnectError("test error")
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    vlc_mock.status.side_effect = None
    vlc_mock.host = "1.1.1.1"
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "idle"
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_REPEAT) is None


@pytest.mark.usefixtures("setup_integration")
async def test_repeat_set_serializes_concurrent_calls(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
) -> None:
    """Test that overlapping repeat_set calls do not interleave VLC commands."""
    first_loop_started = asyncio.Event()
    release_first_loop = asyncio.Event()

    async def loop(state: str) -> None:
        if not first_loop_started.is_set():
            first_loop_started.set()
            await release_first_loop.wait()

    vlc_mock.loop.side_effect = loop
    vlc_mock.reset_mock()

    first = hass.async_create_task(
        hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.REPEAT: RepeatMode.ONE,
            },
            blocking=True,
        )
    )
    await first_loop_started.wait()
    second = hass.async_create_task(
        hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL,
            },
            blocking=True,
        )
    )
    for _ in range(20):
        await asyncio.sleep(0)

    repeat_calls = [c for c in vlc_mock.method_calls if c[0] in ("loop", "repeat")]
    assert repeat_calls == [call.loop("off")]

    release_first_loop.set()
    await first
    await second

    repeat_calls = [c for c in vlc_mock.method_calls if c[0] in ("loop", "repeat")]
    assert repeat_calls == [
        call.loop("off"),
        call.repeat("on"),
        call.loop("on"),
        call.repeat("off"),
    ]
    state = hass.states.get(ENTITY_ID)
    assert state
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == RepeatMode.ALL
    )


@pytest.mark.usefixtures("setup_integration")
async def test_repeat_set_cancelled_publishes_confirmed_mode(
    hass: HomeAssistant,
    vlc_mock: MagicMock,
) -> None:
    """Test that a cancelled repeat_set publishes the mode VLC has confirmed."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL,
        },
        blocking=True,
    )
    repeat_started = asyncio.Event()

    async def repeat(state: str) -> None:
        repeat_started.set()
        await asyncio.Event().wait()

    vlc_mock.repeat.side_effect = repeat

    task = hass.async_create_task(
        hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.REPEAT: RepeatMode.OFF,
            },
            blocking=True,
        )
    )
    await repeat_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_REPEAT) is None


async def test_repeat_set_publishes_mode_when_other_player_fails(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    vlc_mock: MagicMock,
) -> None:
    """Test that a player publishes its new mode when another player fails."""
    failing_mock = create_autospec(Client, instance=True)
    failing_mock.status.return_value = vlc_mock.status.return_value
    failing_mock.get_length.return_value = vlc_mock.get_length.return_value
    failing_mock.get_time.return_value = vlc_mock.get_time.return_value
    failing_mock.info.return_value = vlc_mock.info.return_value
    failing_mock.loop.side_effect = CommandError("test error")
    failing_entry = MockConfigEntry(
        domain=DOMAIN, data={**ENTRY_CONFIG, CONF_HOST: "2.2.2.2"}
    )
    failing_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.vlc_telnet.Client",
        side_effect=lambda **kwargs: (
            failing_mock if kwargs[CONF_HOST] == "2.2.2.2" else vlc_mock
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert failing_entry.state is ConfigEntryState.LOADED
    [failing_entity] = er.async_entries_for_config_entry(
        entity_registry, failing_entry.entry_id
    )
    failing_entity_id = failing_entity.entity_id
    assert hass.states.get(failing_entity_id)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {
                TargetKey.ENTITY_ID: [ENTITY_ID, failing_entity_id],
                MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL,
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == RepeatMode.ALL
    )
