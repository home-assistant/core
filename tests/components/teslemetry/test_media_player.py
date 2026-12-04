"""Test the Teslemetry media player platform."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import mock_restore_cache
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.exceptions import InvalidCommand
from teslemetry_stream import Signal

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import assert_entities, assert_entities_alt, reload_platform, setup_platform
from .const import COMMAND_ERRORS, COMMAND_OK, METADATA_NOSCOPE, VEHICLE_DATA_ALT


async def test_media_player(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the media player entities are correct."""

    entry = await setup_platform(hass, [Platform.MEDIA_PLAYER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


async def test_media_player_alt(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the media player entities are correct."""

    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    entry = await setup_platform(hass, [Platform.MEDIA_PLAYER])
    assert_entities_alt(hass, entry.entry_id, entity_registry, snapshot)


async def test_media_player_noscope(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
) -> None:
    """Tests that the media player entities are correct without required scope."""

    mock_metadata.return_value = METADATA_NOSCOPE
    entry = await setup_platform(hass, [Platform.MEDIA_PLAYER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


async def test_media_player_services(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the media player services work."""

    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    entity_id = "media_player.test_media_player"

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.adjust_volume",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: entity_id,
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert (
            state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.5
        )
        call.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_toggle_playback",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PAUSE,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == MediaPlayerState.PAUSED
        call.assert_called_once()

    # This test will fail without the previous call to pause playback
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_toggle_playback",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PLAY,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == MediaPlayerState.PLAYING
        call.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_next_track",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        call.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_prev_track",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        call.assert_called_once()


@pytest.mark.usefixtures("mock_legacy")
@pytest.mark.parametrize("response", COMMAND_ERRORS)
async def test_media_player_command_errors(hass: HomeAssistant, response: dict) -> None:
    """Tests that vehicle command failures raise HomeAssistantError."""

    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.adjust_volume",
            return_value=response,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: "media_player.test_media_player",
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
            },
            blocking=True,
        )


@pytest.mark.usefixtures("mock_legacy")
async def test_media_player_command_exception(hass: HomeAssistant) -> None:
    """Tests that a command SDK exception raises HomeAssistantError."""

    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.adjust_volume",
            side_effect=InvalidCommand,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: "media_player.test_media_player",
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
            },
            blocking=True,
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_streaming(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
) -> None:
    """Tests that the media player entities with streaming are correct."""

    entry = await setup_platform(hass, [Platform.MEDIA_PLAYER])

    # Stream update
    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.CENTER_DISPLAY: "Off",
                Signal.MEDIA_PLAYBACK_STATUS: None,
                Signal.MEDIA_PLAYBACK_SOURCE: None,
                Signal.MEDIA_AUDIO_VOLUME: None,
                Signal.MEDIA_NOW_PLAYING_DURATION: None,
                Signal.MEDIA_NOW_PLAYING_ELAPSED: None,
                Signal.MEDIA_NOW_PLAYING_ARTIST: None,
                Signal.MEDIA_NOW_PLAYING_ALBUM: None,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.test_media_player")
    assert state == snapshot(name="off")

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.CENTER_DISPLAY: "Driving",
                Signal.MEDIA_PLAYBACK_STATUS: "Playing",
                Signal.MEDIA_PLAYBACK_SOURCE: "Spotify",
                Signal.MEDIA_AUDIO_VOLUME: 2,
                Signal.MEDIA_NOW_PLAYING_DURATION: 60000,
                Signal.MEDIA_NOW_PLAYING_ELAPSED: 5000,
                Signal.MEDIA_NOW_PLAYING_ARTIST: "Test Artist",
                Signal.MEDIA_NOW_PLAYING_ALBUM: "Test Album",
            },
            "createdAt": "2024-10-04T10:55:17.000Z",
        }
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.test_media_player")
    assert state == snapshot(name="on")

    await reload_platform(hass, entry, [Platform.MEDIA_PLAYER])

    # Ensure the restored state is the same as the previous state
    state = hass.states.get("media_player.test_media_player")
    assert state == snapshot(name="on")


@pytest.mark.parametrize(
    "updates",
    [
        pytest.param(
            [
                ({Signal.MEDIA_PLAYBACK_STATUS: "Playing"}, MediaPlayerState.PLAYING),
                ({Signal.CENTER_DISPLAY: "Driving"}, MediaPlayerState.PLAYING),
                ({Signal.CENTER_DISPLAY: "On"}, MediaPlayerState.PLAYING),
                ({Signal.CENTER_DISPLAY: "Off"}, MediaPlayerState.OFF),
            ],
            id="playback_known",
        ),
        pytest.param(
            [
                ({Signal.CENTER_DISPLAY: "Driving"}, STATE_UNKNOWN),
                ({Signal.CENTER_DISPLAY: "On"}, MediaPlayerState.IDLE),
                ({Signal.CENTER_DISPLAY: "Off"}, MediaPlayerState.OFF),
            ],
            id="playback_unknown",
        ),
        pytest.param(
            [
                ({Signal.CENTER_DISPLAY: "Off"}, MediaPlayerState.OFF),
                ({Signal.MEDIA_PLAYBACK_STATUS: "Playing"}, MediaPlayerState.OFF),
                ({Signal.CENTER_DISPLAY: "On"}, MediaPlayerState.PLAYING),
            ],
            id="playback_while_display_off",
        ),
        pytest.param(
            [
                (
                    {
                        Signal.CENTER_DISPLAY: "Off",
                        Signal.MEDIA_PLAYBACK_STATUS: "Playing",
                    },
                    MediaPlayerState.OFF,
                ),
                ({Signal.MEDIA_PLAYBACK_STATUS: "Paused"}, MediaPlayerState.OFF),
                ({Signal.CENTER_DISPLAY: "Driving"}, MediaPlayerState.PAUSED),
            ],
            id="playback_changes_while_display_off",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_streaming_center_display(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    updates: list[tuple[dict[Signal, str], str]],
) -> None:
    """Test center display changes do not override a known playback state."""

    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    for data, expected in updates:
        mock_add_listener.send(
            {
                "vin": VEHICLE_DATA_ALT["response"]["vin"],
                "data": data,
                "createdAt": "2024-10-04T10:45:17.537Z",
            }
        )
        await hass.async_block_till_done()
        assert hass.states.get("media_player.test_media_player").state == expected


async def test_update_streaming_restore_then_display_off(
    hass: HomeAssistant, mock_add_listener: AsyncMock
) -> None:
    """Test a restored playing state stays off when the car is asleep."""

    entity_id = "media_player.test_media_player"
    mock_restore_cache(hass, (State(entity_id, MediaPlayerState.PLAYING),))

    await setup_platform(hass, [Platform.MEDIA_PLAYER])
    assert hass.states.get(entity_id).state == MediaPlayerState.PLAYING

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.CENTER_DISPLAY: "Off",
                Signal.MEDIA_PLAYBACK_STATUS: "Playing",
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == MediaPlayerState.OFF


async def test_update_streaming_restore_off_then_playing(
    hass: HomeAssistant, mock_add_listener: AsyncMock
) -> None:
    """Test a restored off state stays off until the display turns on."""

    entity_id = "media_player.test_media_player"
    mock_restore_cache(hass, (State(entity_id, MediaPlayerState.OFF),))

    await setup_platform(hass, [Platform.MEDIA_PLAYER])
    assert hass.states.get(entity_id).state == MediaPlayerState.OFF

    for data, expected in (
        ({Signal.MEDIA_PLAYBACK_STATUS: "Playing"}, MediaPlayerState.OFF),
        ({Signal.CENTER_DISPLAY: "Driving"}, MediaPlayerState.PLAYING),
    ):
        mock_add_listener.send(
            {
                "vin": VEHICLE_DATA_ALT["response"]["vin"],
                "data": data,
                "createdAt": "2024-10-04T10:45:17.537Z",
            }
        )
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == expected


async def test_update_streaming_restore_channel(hass: HomeAssistant) -> None:
    """Test the streaming media player restores the station, not a playlist."""

    entity_id = "media_player.test_media_player"
    mock_restore_cache(
        hass,
        (
            State(
                entity_id,
                MediaPlayerState.PLAYING,
                attributes={
                    MediaPlayerEntityStateAttribute.MEDIA_CHANNEL: "Test Station",
                    MediaPlayerEntityStateAttribute.MEDIA_PLAYLIST: "Stale Playlist",
                },
            ),
        ),
    )

    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    state = hass.states.get(entity_id)
    assert state.state == MediaPlayerState.PLAYING
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_CHANNEL]
        == "Test Station"
    )
    assert MediaPlayerEntityStateAttribute.MEDIA_PLAYLIST not in state.attributes


async def test_streaming_play_while_display_off(
    hass: HomeAssistant, mock_add_listener: AsyncMock
) -> None:
    """Test a play command does not turn a display-off entity on."""

    entity_id = "media_player.test_media_player"
    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.CENTER_DISPLAY: "Off",
                Signal.MEDIA_PLAYBACK_STATUS: "Paused",
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_toggle_playback",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PLAY,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        call.assert_called_once()
    assert hass.states.get(entity_id).state == MediaPlayerState.OFF

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {Signal.CENTER_DISPLAY: "On"},
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == MediaPlayerState.PLAYING


@pytest.mark.parametrize(
    ("restored", "expected"),
    [
        pytest.param(MediaPlayerState.PLAYING, MediaPlayerState.PLAYING, id="playing"),
        pytest.param(MediaPlayerState.PAUSED, MediaPlayerState.PAUSED, id="paused"),
        pytest.param(MediaPlayerState.OFF, MediaPlayerState.IDLE, id="off"),
    ],
)
async def test_streaming_center_display_keeps_restored_playback(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    restored: MediaPlayerState,
    expected: MediaPlayerState,
) -> None:
    """Test a center display change keeps a restored playback state."""

    entity_id = "media_player.test_media_player"
    mock_restore_cache(hass, (State(entity_id, restored),))

    await setup_platform(hass, [Platform.MEDIA_PLAYER])
    assert hass.states.get(entity_id).state == restored

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {Signal.CENTER_DISPLAY: "On"},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == expected


@pytest.mark.parametrize(
    ("restored", "service", "expected"),
    [
        pytest.param(
            MediaPlayerState.PLAYING,
            MediaPlayerService.MEDIA_PAUSE,
            MediaPlayerState.PAUSED,
            id="pause",
        ),
        pytest.param(
            MediaPlayerState.PAUSED,
            MediaPlayerService.MEDIA_PLAY,
            MediaPlayerState.PLAYING,
            id="play",
        ),
    ],
)
async def test_streaming_center_display_keeps_commanded_playback(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    restored: MediaPlayerState,
    service: str,
    expected: MediaPlayerState,
) -> None:
    """Test a center display change keeps the playback state set by a command."""

    entity_id = "media_player.test_media_player"
    mock_restore_cache(hass, (State(entity_id, restored),))

    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_toggle_playback",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    assert hass.states.get(entity_id).state == expected

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {Signal.CENTER_DISPLAY: "On"},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == expected


@pytest.mark.parametrize(
    ("service", "calls"),
    [
        pytest.param(MediaPlayerService.MEDIA_PLAY, 0, id="play"),
        pytest.param(MediaPlayerService.MEDIA_PAUSE, 1, id="pause"),
    ],
)
async def test_streaming_commands_while_display_off_and_playing(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    service: str,
    calls: int,
) -> None:
    """Test commands follow the playback state while the display is off."""

    entity_id = "media_player.test_media_player"
    await setup_platform(hass, [Platform.MEDIA_PLAYER])

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.CENTER_DISPLAY: "Off",
                Signal.MEDIA_PLAYBACK_STATUS: "Playing",
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.media_toggle_playback",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        assert call.call_count == calls
    assert hass.states.get(entity_id).state == MediaPlayerState.OFF
