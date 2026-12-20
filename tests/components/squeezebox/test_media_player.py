"""Tests for the squeezebox media player component."""

from datetime import timedelta
import json
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEnqueue,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.components.squeezebox.const import (
    ATTR_ANNOUNCE_TIMEOUT,
    ATTR_ANNOUNCE_VOLUME,
    DISCOVERY_INTERVAL,
    DOMAIN,
    PLAYER_UPDATE_INTERVAL,
    SENSOR_UPDATE_INTERVAL,
)
from homeassistant.components.squeezebox.services import (
    SqueezeboxService,
    SqueezeboxServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_registry import EntityRegistry
from homeassistant.util.dt import utcnow

from .conftest import FAKE_VALID_ITEM_ID, TEST_MAC, VOLUME_STEP


@pytest.fixture(autouse=True)
def squeezebox_media_player_platform():
    """Only set up the media_player platform for squeezebox tests."""
    with patch(
        "homeassistant.components.squeezebox.PLATFORMS", [Platform.MEDIA_PLAYER]
    ):
        yield


@pytest.fixture(autouse=True)
def mock_discovery():
    """Mock discovery of squeezebox players."""
    with patch("homeassistant.components.squeezebox.media_player.async_discover"):
        yield


async def test_entity_registry(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    configured_player: MagicMock,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
) -> None:
    """Test squeezebox media_player entity registered in the entity registry."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_squeezebox_new_player_discovery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    lms: MagicMock,
    player_factory: MagicMock,
    freezer: FrozenDateTimeFactory,
    setup_squeezebox: MockConfigEntry,
) -> None:
    """Test discovery of a new squeezebox player."""
    # Initial setup with one player (from the 'lms' fixture)
    # await setup_squeezebox
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("media_player.test_player") is not None
    assert hass.states.get("media_player.test_player_2") is None

    # Simulate a new player appearing
    new_player_mock = player_factory(TEST_MAC[1])
    lms.async_get_players.return_value = [
        lms.async_get_players.return_value[0],
        new_player_mock,
    ]

    freezer.tick(timedelta(seconds=DISCOVERY_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player_2") is not None


async def test_squeezebox_player_rediscovery(
    hass: HomeAssistant,
    lms: MagicMock,
    player_factory: MagicMock,
    configured_player: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rediscovery of a squeezebox player."""

    assert hass.states.get("media_player.test_player").state == MediaPlayerState.IDLE

    # Make the player appear unavailable
    configured_player.connected = False
    freezer.tick(timedelta(seconds=PLAYER_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == STATE_UNAVAILABLE

    # Discovery returns a new Player instance on every run
    rediscovered_player = player_factory(TEST_MAC[0])
    rediscovered_player.connected = False
    lms.async_get_players.return_value = [rediscovered_player]
    configured_player.async_update.reset_mock()

    # Make the player available again
    configured_player.connected = True
    freezer.tick(timedelta(seconds=DISCOVERY_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    rediscovered_player.async_update.assert_not_awaited()
    configured_player.async_update.assert_awaited_once()

    freezer.tick(timedelta(seconds=PLAYER_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == MediaPlayerState.IDLE


async def test_squeezebox_discovery_skips_available_player(
    hass: HomeAssistant,
    lms: MagicMock,
    player_factory: MagicMock,
    configured_player: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test discovery does not query a known player that is available."""
    rediscovered_player = player_factory(TEST_MAC[0])
    lms.async_get_players.return_value = [
        rediscovered_player,
        player_factory(TEST_MAC[1]),
    ]

    freezer.tick(timedelta(seconds=DISCOVERY_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    rediscovered_player.async_update.assert_not_awaited()
    rediscovered_player.async_query.assert_not_awaited()
    assert hass.states.get("media_player.test_player").state == MediaPlayerState.IDLE
    assert hass.states.get("media_player.test_player_2") is not None


@pytest.mark.parametrize(
    ("service", "state"),
    [(MediaPlayerService.TURN_ON, True), (MediaPlayerService.TURN_OFF, False)],
)
async def test_squeezebox_turn_on_off(
    hass: HomeAssistant, configured_player: MagicMock, service: str, state: bool
) -> None:
    """Test turn on service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_set_power.assert_called_once_with(state)


async def test_squeezebox_state(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test determining the MediaPlayerState."""

    configured_player.power = True
    configured_player.mode = "stop"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == MediaPlayerState.IDLE

    configured_player.mode = "play"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == MediaPlayerState.PLAYING

    configured_player.mode = "pause"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == MediaPlayerState.PAUSED

    configured_player.power = False
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == MediaPlayerState.OFF


async def test_squeezebox_volume_up(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test volume up service call."""
    configured_player.volume = 50
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_set_volume.assert_called_once_with(
        str(configured_player.volume + VOLUME_STEP)
    )


async def test_squeezebox_volume_down(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test volume down service call."""
    configured_player.volume = 50
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_set_volume.assert_called_once_with(
        str(configured_player.volume - VOLUME_STEP)
    )


async def test_squeezebox_volume_set(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test volume set service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
        },
        blocking=True,
    )
    configured_player.async_set_volume.assert_called_once_with("50")


async def test_squeezebox_volume_property(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test volume property."""

    configured_player.volume = 50
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )

    configured_player.volume = None
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        not in hass.states.get("media_player.test_player").attributes
    )


async def test_squeezebox_mute(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test mute service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )
    configured_player.async_set_muting.assert_called_once_with(True)


async def test_squeezebox_unmute(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test unmute service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: False,
        },
        blocking=True,
    )
    configured_player.async_set_muting.assert_called_once_with(False)


async def test_squeezebox_mute_property(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the mute property."""

    configured_player.muting = True
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is True
    )

    configured_player.muting = False
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is False
    )


async def test_squeezebox_repeat_mode(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test set repeat mode service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL,
        },
        blocking=True,
    )
    configured_player.async_set_repeat.assert_called_once_with("playlist")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.REPEAT: RepeatMode.ONE,
        },
        blocking=True,
    )
    configured_player.async_set_repeat.assert_called_with("song")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.REPEAT: RepeatMode.OFF,
        },
        blocking=True,
    )
    configured_player.async_set_repeat.assert_called_with("none")


async def test_squeezebox_repeat_mode_property(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the repeat mode property."""
    configured_player.repeat = "playlist"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_REPEAT
        ]
        == RepeatMode.ALL
    )

    configured_player.repeat = "song"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_REPEAT
        ]
        == RepeatMode.ONE
    )

    configured_player.repeat = "none"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_REPEAT
        ]
        == RepeatMode.OFF
    )


async def test_squeezebox_shuffle(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test set shuffle service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SHUFFLE_SET,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.SHUFFLE: True,
        },
        blocking=True,
    )
    configured_player.async_set_shuffle.assert_called_once_with("song")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SHUFFLE_SET,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.SHUFFLE: False,
        },
        blocking=True,
    )
    configured_player.async_set_shuffle.assert_called_with("none")
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is False
    )


async def test_squeezebox_shuffle_property(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the shuffle property."""

    configured_player.shuffle = "song"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is True
    )

    configured_player.shuffle = "none"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is False
    )


async def test_squeezebox_play(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test play service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_PLAY,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_play.assert_called_once()


async def test_squeezebox_play_media_with_announce(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test play service call with announce."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.ANNOUNCE: True,
        },
        blocking=True,
    )
    configured_player.async_load_url.assert_called_once_with(
        FAKE_VALID_ITEM_ID, "announce"
    )


@pytest.mark.parametrize(
    "announce_volume",
    ["0.2", 0.2],
)
async def test_squeezebox_play_media_with_announce_volume(
    hass: HomeAssistant, configured_player: MagicMock, announce_volume: str | int
) -> None:
    """Test play service call with announce."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.ANNOUNCE: True,
            MediaPlayerServiceArgument.EXTRA: {ATTR_ANNOUNCE_VOLUME: announce_volume},
        },
        blocking=True,
    )
    configured_player.set_announce_volume.assert_called_once_with(20)
    configured_player.async_load_url.assert_called_once_with(
        FAKE_VALID_ITEM_ID, "announce"
    )


@pytest.mark.parametrize("announce_volume", ["1.1", 1.1, "text", "-1", -1, 0, "0"])
async def test_squeezebox_play_media_with_announce_volume_invalid(
    hass: HomeAssistant, configured_player: MagicMock, announce_volume: str | int
) -> None:
    """Test play service call with announce and volume zero."""
    with pytest.raises(
        ServiceValidationError,
        match=(
            "announce_volume must be a number greater than 0"
            " and less than or equal to 1"
        ),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
                MediaPlayerServiceArgument.ANNOUNCE: True,
                MediaPlayerServiceArgument.EXTRA: {
                    ATTR_ANNOUNCE_VOLUME: announce_volume
                },
            },
            blocking=True,
        )


@pytest.mark.parametrize("announce_timeout", ["-1", "text", -1, 0, "0"])
async def test_squeezebox_play_media_with_announce_timeout_invalid(
    hass: HomeAssistant, configured_player: MagicMock, announce_timeout: str | int
) -> None:
    """Test play service call with announce and invalid timeout."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
                MediaPlayerServiceArgument.ANNOUNCE: True,
                MediaPlayerServiceArgument.EXTRA: {
                    ATTR_ANNOUNCE_TIMEOUT: announce_timeout
                },
            },
            blocking=True,
        )


@pytest.mark.parametrize("announce_timeout", ["100", 100])
async def test_squeezebox_play_media_with_announce_timeout(
    hass: HomeAssistant, configured_player: MagicMock, announce_timeout: str | int
) -> None:
    """Test play service call with announce."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.ANNOUNCE: True,
            MediaPlayerServiceArgument.EXTRA: {ATTR_ANNOUNCE_TIMEOUT: announce_timeout},
        },
        blocking=True,
    )
    configured_player.set_announce_timeout.assert_called_once_with(100)
    configured_player.async_load_url.assert_called_once_with(
        FAKE_VALID_ITEM_ID, "announce"
    )


async def test_squeezebox_play_pause(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test play/pause service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_PLAY_PAUSE,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_toggle_pause.assert_called_once()


async def test_squeezebox_pause(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test pause service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_PAUSE,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_pause.assert_called_once()


async def test_squeezebox_seek(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test seek service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
        },
        blocking=True,
    )
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.SEEK_POSITION: 100,
        },
        blocking=True,
    )
    configured_player.async_time.assert_called_once_with(100)


async def test_squeezebox_stop(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test stop service call."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_STOP,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_stop.assert_called_once()


async def test_squeezebox_load_playlist(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test load a playlist."""
    # load a playlist by number
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.PLAYLIST,
        },
        blocking=True,
    )
    assert configured_player.async_load_playlist.call_count == 1

    # load a list of urls
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: json.dumps(
                {
                    "urls": [
                        {"url": FAKE_VALID_ITEM_ID},
                        {"url": FAKE_VALID_ITEM_ID + "_2"},
                    ],
                    "index": "0",
                }
            ),
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.PLAYLIST,
        },
        blocking=True,
    )
    assert configured_player.async_load_playlist.call_count == 2

    # clear the playlist
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.CLEAR_PLAYLIST,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_clear_playlist.assert_called_once()


async def test_squeezebox_enqueue(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test the various enqueue service calls."""

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
        },
        blocking=True,
    )
    configured_player.async_load_url.assert_called_once_with(FAKE_VALID_ITEM_ID, "add")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.NEXT,
        },
        blocking=True,
    )
    configured_player.async_load_url.assert_called_with(FAKE_VALID_ITEM_ID, "insert")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.PLAY,
        },
        blocking=True,
    )
    configured_player.async_load_url.assert_called_with(FAKE_VALID_ITEM_ID, "play_now")


async def test_squeezebox_skip_tracks(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test track skipping service calls."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.PLAYLIST,
        },
        blocking=True,
    )
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_NEXT_TRACK,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_index.assert_called_once_with("+1")

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_PREVIOUS_TRACK,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_index.assert_called_with("-1")


async def test_squeezebox_call_query(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test query service call."""
    await hass.services.async_call(
        DOMAIN,
        SqueezeboxService.CALL_QUERY,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            SqueezeboxServiceArgument.COMMAND: "test_command",
            SqueezeboxServiceArgument.PARAMETERS: ["param1", "param2"],
        },
        blocking=True,
    )
    configured_player.async_query.assert_called_with("test_command", "param1", "param2")


async def test_squeezebox_call_method(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test method call service call."""
    await hass.services.async_call(
        DOMAIN,
        SqueezeboxService.CALL_METHOD,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            SqueezeboxServiceArgument.COMMAND: "test_command",
            SqueezeboxServiceArgument.PARAMETERS: ["param1", "param2"],
        },
        blocking=True,
    )
    configured_player.async_query.assert_called_with("test_command", "param1", "param2")


async def test_squeezebox_invalid_state(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test handling an unexpected state from pysqueezebox."""
    configured_player.mode = "invalid"
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").state == STATE_UNKNOWN


async def test_squeezebox_server_discovery(
    hass: HomeAssistant,
    lms: MagicMock,
    lms_factory: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test discovery of a squeezebox server."""

    async def mock_async_discover(callback):
        """Mock the async_discover function of pysqueezebox."""
        return callback(lms_factory(2))

    lms.async_prepared_status.return_value = {}

    with (
        patch(
            "homeassistant.components.squeezebox.Server",
            return_value=lms,
        ),
        patch(
            "homeassistant.components.squeezebox.media_player.async_discover",
            mock_async_discover,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        # how do we check that a config flow started?


async def test_squeezebox_join(hass: HomeAssistant, configured_players: list) -> None:
    """Test joining a squeezebox player."""

    # join a valid player
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.JOIN,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.GROUP_MEMBERS: ["media_player.test_player_2"],
        },
        blocking=True,
    )
    configured_players[0].async_sync.assert_called_once_with(
        configured_players[1].player_id
    )

    # try to join an invalid player
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.JOIN,
            {
                TargetKey.ENTITY_ID: "media_player.test_player",
                MediaPlayerServiceArgument.GROUP_MEMBERS: ["media_player.invalid"],
            },
            blocking=True,
        )


async def test_squeezebox_unjoin(
    hass: HomeAssistant, configured_player: MagicMock
) -> None:
    """Test unjoining a squeezebox player."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.UNJOIN,
        {TargetKey.ENTITY_ID: "media_player.test_player"},
        blocking=True,
    )
    configured_player.async_unsync.assert_called_once()


async def test_squeezebox_media_content_properties(
    hass: HomeAssistant,
    configured_player: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test media_content_id and media_content_type properties."""
    playlist_urls = [
        {"url": "test_title"},
        {"url": "test_title_2"},
    ]
    configured_player.current_index = 0
    configured_player.playlist = playlist_urls
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.test_player").attributes[
        MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID
    ] == json.dumps({"index": 0, "urls": playlist_urls})
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE
        ]
        == MediaType.PLAYLIST
    )

    configured_player.url = "test_url"
    configured_player.playlist = [{"url": "test_url"}]
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID
        ]
        == "test_url"
    )
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE
        ]
        == MediaType.MUSIC
    )

    configured_player.playlist = None
    configured_player.url = None
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID
        not in hass.states.get("media_player.test_player").attributes
    )
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE
        not in hass.states.get("media_player.test_player").attributes
    )


async def test_squeezebox_media_position_property(
    hass: HomeAssistant, configured_player: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test media_position property."""
    configured_player.time = 100
    configured_player.async_update = AsyncMock(
        side_effect=lambda: setattr(configured_player, "time", 105)
    )
    last_update = utcnow()
    freezer.tick(timedelta(seconds=SENSOR_UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.test_player").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_POSITION
        ]
        == 105
    )
    assert (
        (
            hass.states.get("media_player.test_player").attributes[
                MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
            ]
        )
        > last_update
    )
