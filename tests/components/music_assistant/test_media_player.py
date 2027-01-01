"""Test Music Assistant media player entities."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, call, patch

from music_assistant_client import MusicAssistantClient
from music_assistant_client.exceptions import InvalidServerVersion
from music_assistant_client.helpers import LinkedUser
from music_assistant_models.auth import AuthProviderType
from music_assistant_models.constants import PLAYER_CONTROL_NONE
from music_assistant_models.enums import (
    EventType,
    ImageType,
    MediaType,
    PlayerFeature,
    QueueOption,
)
from music_assistant_models.errors import UserNotFoundError
from music_assistant_models.media_items import MediaItemImage, SearchResults, Track
from music_assistant_models.player import PlayerMedia, PlayerSource
import probatio
import pytest
from pytest_homeassistant.common import (
    AsyncMock,
    MockUser,
    mock_config_flow,
    mock_platform,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import paths
from yarl import URL

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.music_assistant.const import DOMAIN
from homeassistant.components.music_assistant.media_player import (
    PLAY_MEDIA_ROUTING_SCHEMA_VERSION,
    MusicAssistantPlayer,
)
from homeassistant.components.music_assistant.services import (
    MusicAssistantService,
    MusicAssistantServiceArgument,
)
from homeassistant.components.tts import DATA_TTS_MANAGER
from homeassistant.config_entries import ConfigFlow, HomeAssistantError
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import Context, HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.setup import async_setup_component

from .common import (
    create_library_tracks_from_fixture,
    create_players_from_fixture,
    load_and_parse_fixture,
    setup_integration_from_fixtures,
    snapshot_music_assistant_entities,
    trigger_subscription_callback,
)

from tests.components.tts.common import (
    DEFAULT_LANG,
    MockTTSEntity,
    mock_config_entry_setup,
)

MOCK_USER_ID = "c7a700ca85784a458e210da573fab731"

MOCK_TRACK = Track(
    item_id="1",
    provider="library",
    name="Test Track",
    provider_mappings={},
)
MOCK_TTS_ENTITY_ID = "tts.test"
MOCK_SECOND_TTS_ENTITY_ID = "tts.second"


class MockTTSConfigFlow(ConfigFlow):
    """Config flow for the mock text-to-speech integration."""


class MockSecondTTSEntity(MockTTSEntity):
    """Second mock text-to-speech entity."""

    _attr_name = "Second"


@pytest.fixture(name="tts_entities")
async def tts_entities_fixture(hass: HomeAssistant) -> None:
    """Set up two text-to-speech entities, of which the first is the default engine."""
    assert await async_setup_component(hass, "media_source", {})
    for test_domain, tts_entity in (
        ("test", MockTTSEntity(DEFAULT_LANG)),
        ("test2", MockSecondTTSEntity(DEFAULT_LANG)),
    ):
        mock_platform(hass, f"{test_domain}.config_flow")
        with mock_config_flow(test_domain, MockTTSConfigFlow):
            await mock_config_entry_setup(hass, tts_entity, test_domain=test_domain)


@pytest.mark.parametrize(
    ("mass_icon", "mdi_icon"),
    [
        pytest.param("speaker", "mdi:speaker", id="speaker"),
        pytest.param("speakers", "mdi:speaker-multiple", id="speakers"),
        pytest.param("tv", "mdi:television", id="tv"),
        pytest.param("smartphone", "mdi:cellphone", id="smartphone"),
        pytest.param("google-nest", "mdi:speaker", id="fallback"),
        pytest.param("mdi-speaker", "mdi:speaker", id="legacy-mdi-dash"),
        pytest.param("mdi:speaker", "mdi:speaker", id="legacy-mdi-colon"),
    ],
)
def test_player_icon(
    music_assistant_client: MagicMock, mass_icon: str, mdi_icon: str
) -> None:
    """Test Music Assistant player icon mapping."""
    player = create_players_from_fixture()[0]
    player.icon = mass_icon
    music_assistant_client.players._players[player.player_id] = player

    entity = MusicAssistantPlayer(music_assistant_client, player.player_id)

    assert entity.icon == mdi_icon


async def test_media_player(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    music_assistant_client: MagicMock,
) -> None:
    """Test media player."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    snapshot_music_assistant_entities(
        hass, entity_registry, snapshot, Platform.MEDIA_PLAYER
    )


async def test_media_player_basic_actions(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity basic actions (play/stop/pause etc.)."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    for action, cmd in (
        (MediaPlayerService.MEDIA_PLAY, "play"),
        (MediaPlayerService.MEDIA_PAUSE, "pause"),
        (MediaPlayerService.MEDIA_STOP, "stop"),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, "previous"),
        (MediaPlayerService.MEDIA_NEXT_TRACK, "next"),
        (MediaPlayerService.VOLUME_UP, "volume_up"),
        (MediaPlayerService.VOLUME_DOWN, "volume_down"),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            action,
            {
                TargetKey.ENTITY_ID: entity_id,
            },
            blocking=True,
        )

        assert music_assistant_client.send_command.call_count == 1
        assert music_assistant_client.send_command.call_args == call(
            f"players/cmd/{cmd}", player_id=mass_player_id
        )
        music_assistant_client.send_command.reset_mock()


async def test_media_player_seek_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity seek action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        "media_seek",
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.SEEK_POSITION: 100,
        },
        blocking=True,
    )

    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/seek", player_id=mass_player_id, position=100
    )


@pytest.mark.parametrize(
    ("volume_level", "expected_volume"),
    [
        (0.5, 50),
        # these would land 1% low if truncated (0.29 * 100 == 28.999...)
        (0.29, 29),
        (0.57, 57),
        (0.58, 58),
    ],
)
async def test_media_player_volume_set_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    volume_level: float,
    expected_volume: int,
) -> None:
    """Test media_player entity volume_set action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.VOLUME_LEVEL: volume_level,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/volume_set",
        player_id=mass_player_id,
        volume_level=expected_volume,
    )


async def test_media_player_volume_mute_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity volume_mute action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/volume_mute", player_id=mass_player_id, muted=True
    )


async def test_media_player_turn_on_off_actions(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity turn_on/turn_off actions."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    for action, pwr in (
        (MediaPlayerService.TURN_ON, True),
        (MediaPlayerService.TURN_OFF, False),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            action,
            {
                TargetKey.ENTITY_ID: entity_id,
            },
            blocking=True,
        )
        assert music_assistant_client.send_command.call_count == 1
        assert music_assistant_client.send_command.call_args == call(
            "players/cmd/power", player_id=mass_player_id, powered=pwr
        )
        music_assistant_client.send_command.reset_mock()


async def test_media_player_shuffle_set_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity shuffle_set action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SHUFFLE_SET,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.SHUFFLE: True,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/shuffle",
        queue_id=mass_player_id,
        shuffle_enabled=True,
        require_schema=None,
    )


async def test_media_player_repeat_set_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity repeat_set action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.REPEAT: "one",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/repeat",
        queue_id=mass_player_id,
        repeat_mode="one",
        require_schema=None,
    )


async def test_media_player_join_players_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity join_players action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.JOIN,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.GROUP_MEMBERS: [
                "media_player.my_super_test_player_2"
            ],
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/group_many",
        target_player=mass_player_id,
        child_player_ids=["00:00:00:00:00:02"],
    )
    # test again with invalid source player
    music_assistant_client.send_command.reset_mock()
    with pytest.raises(
        HomeAssistantError, match="Entity media_player.blah_blah not found"
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.JOIN,
            {
                TargetKey.ENTITY_ID: entity_id,
                MediaPlayerServiceArgument.GROUP_MEMBERS: ["media_player.blah_blah"],
            },
            blocking=True,
        )


async def test_media_player_unjoin_player_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity unjoin player action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.UNJOIN,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/ungroup", player_id=mass_player_id
    )


async def test_media_player_clear_playlist_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity clear_playlist action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.CLEAR_PLAYLIST,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/clear", queue_id=mass_player_id, require_schema=None
    )


async def test_media_player_play_media_action_legacy(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player (advanced) play_media action.

    Legacy test for servers with API schema < 33
    """
    music_assistant_client.server_info.schema_version = 1

    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state

    # test simple play_media call with URI as media_id and no media type
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test simple play_media call with URI and enqueue specified
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.ENQUEUE: "add",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=QueueOption.ADD,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test basic play_media call with URL and radio mode specified
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.RADIO_MODE: True,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=True,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test play_media call with media id and media type specified
    music_assistant_client.send_command.reset_mock()
    music_assistant_client.music.get_item = AsyncMock(return_value=MOCK_TRACK)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "1",
            MusicAssistantServiceArgument.MEDIA_TYPE: "track",
        },
        blocking=True,
    )
    assert music_assistant_client.music.get_item.call_count == 1
    assert music_assistant_client.music.get_item.call_args == call(
        MediaType.TRACK, "1", "library"
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=[MOCK_TRACK.uri],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test play_media call by name
    music_assistant_client.send_command.reset_mock()
    music_assistant_client.music.get_item_by_name = AsyncMock(return_value=MOCK_TRACK)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "test",
            MusicAssistantServiceArgument.ARTIST: "artist",
            MusicAssistantServiceArgument.ALBUM: "album",
        },
        blocking=True,
    )
    assert music_assistant_client.music.get_item_by_name.call_count == 1
    assert music_assistant_client.music.get_item_by_name.call_args == call(
        name="test",
        artist="artist",
        album="album",
        media_type=None,
        user=None,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=[MOCK_TRACK.uri],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test with username
    # valid name
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.ENQUEUE: "add",
            MusicAssistantServiceArgument.USERNAME: "user_user",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=QueueOption.ADD,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        username="user_user",
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


async def test_media_player_play_media_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player (advanced) play_media action.

    Test for servers with API schema >= 33
    """
    music_assistant_client.server_info.schema_version = 33

    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state

    # For the following test, make verify item uri indicate a valid uri
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)

    # test simple play_media call with URI as media_id and no media type
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test simple play_media call with URI and enqueue specified
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.ENQUEUE: "add",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=QueueOption.ADD,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test basic play_media call with URL and radio mode specified
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.RADIO_MODE: True,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=True,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test play_media call with media id and media type specified
    ## numeric media id with media_type must verify as library item
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "1",
            MusicAssistantServiceArgument.MEDIA_TYPE: "audiobook",
            MusicAssistantServiceArgument.ENQUEUE: "add",
            MusicAssistantServiceArgument.USERNAME: "user_user",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["library://audiobook/1"],
        option=QueueOption.ADD,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        username="user_user",
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test play_media call by name as fallback if item uri is invalid
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=False)

    music_assistant_client.send_command.reset_mock()
    music_assistant_client.music.get_item_by_name = AsyncMock(return_value=MOCK_TRACK)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "test",
            MusicAssistantServiceArgument.ARTIST: "artist",
            MusicAssistantServiceArgument.ALBUM: "album",
        },
        blocking=True,
    )
    assert music_assistant_client.music.get_item_by_name.call_count == 1
    assert music_assistant_client.music.get_item_by_name.call_args == call(
        name="test",
        artist="artist",
        album="album",
        media_type=None,
        user=None,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=[MOCK_TRACK.uri],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )

    # test with username and valid item uris
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    # valid name
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.ENQUEUE: "add",
            MusicAssistantServiceArgument.USERNAME: "user_user",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=QueueOption.ADD,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        username="user_user",
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


async def test_media_player_play_media_default_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that play media defaults to the calling Home Assistant user.

    The calling user is forwarded as a soft (required=False) provider-link user
    reference; the server resolves it to a Music Assistant user by provider link
    (or plays as the default account).
    """
    music_assistant_client.server_info.schema_version = 44
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"

    user = MockUser(is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
        },
        blocking=True,
        context=Context(user_id=user.id),
    )
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        user={"provider": "homeassistant", "user_id": user.id, "required": False},
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


async def test_media_player_play_media_default_user_older_server(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that older servers (no provider-link support) simply do not impersonate."""
    # the provider-link user reference is only sent to schema >= 44 servers; being
    # soft (required=False), it gracefully degrades to no impersonation at all
    music_assistant_client.server_info.schema_version = 35
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"

    user = MockUser(is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
        },
        blocking=True,
        context=Context(user_id=user.id),
    )
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


async def test_media_player_play_media_explicit_user_override(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that an explicit username takes precedence over the calling user."""
    music_assistant_client.server_info.schema_version = 44
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"

    user = MockUser(is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.USERNAME: "user_admin",
        },
        blocking=True,
        context=Context(user_id=user.id),
    )
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        user="user_admin",
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


async def test_media_player_play_media_unknown_username(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that a username the server does not know raises a translated error."""
    music_assistant_client.server_info.schema_version = 44
    music_assistant_client.music.verify_item_uri = AsyncMock(
        side_effect=UserNotFoundError(
            "A user with user id or name nobody is not available."
        )
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: entity_id,
                MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
                MusicAssistantServiceArgument.USERNAME: "nobody",
            },
            blocking=True,
        )
    assert err.value.translation_key == "invalid_username"
    assert err.value.translation_placeholders == {"username": "nobody"}


async def test_media_player_play_media_user_not_found_without_username(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that a UserNotFoundError without an explicit username is not mislabeled."""
    music_assistant_client.server_info.schema_version = 44
    music_assistant_client.music.verify_item_uri = AsyncMock(
        side_effect=UserNotFoundError(
            "A user with user id or name nobody is not available."
        )
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: entity_id,
                MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            },
            blocking=True,
        )
    assert not isinstance(err.value, ServiceValidationError)


@pytest.mark.parametrize(
    ("service_data", "expected_media", "expected_start_item"),
    [
        pytest.param(
            {
                MusicAssistantServiceArgument.MEDIA_ID: "spotify://podcast/1234",
                MusicAssistantServiceArgument.MEDIA_TYPE: "podcast",
                MusicAssistantServiceArgument.START_ITEM: "latest",
            },
            ["spotify://podcast/1234"],
            "latest",
            id="podcast_latest_episode",
        ),
        pytest.param(
            {
                MusicAssistantServiceArgument.MEDIA_ID: "2",
                MusicAssistantServiceArgument.MEDIA_TYPE: "podcast",
                MusicAssistantServiceArgument.START_ITEM: "newest",
            },
            ["library://podcast/2"],
            "newest",
            id="library_podcast_newest_episode",
        ),
        pytest.param(
            {
                MusicAssistantServiceArgument.MEDIA_ID: "spotify://playlist/1234",
                MusicAssistantServiceArgument.START_ITEM: "spotify://track/5678",
            },
            ["spotify://playlist/1234"],
            "spotify://track/5678",
            id="playlist_from_track_uri",
        ),
        pytest.param(
            {
                MusicAssistantServiceArgument.MEDIA_ID: "spotify://album/1234",
                MusicAssistantServiceArgument.START_ITEM: "Wheat Kings",
            },
            ["spotify://album/1234"],
            "Wheat Kings",
            id="album_from_track_name",
        ),
        pytest.param(
            {
                MusicAssistantServiceArgument.MEDIA_ID: "library://playlist/1",
                MusicAssistantServiceArgument.START_ITEM: 42,
            },
            ["library://playlist/1"],
            "42",
            id="numeric_item_id_coerced_to_string",
        ),
    ],
)
async def test_media_player_play_media_start_item(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    service_data: dict[str, Any],
    expected_media: list[str],
    expected_start_item: str,
) -> None:
    """Test that the start item is forwarded to the server's play_media command."""
    music_assistant_client.server_info.schema_version = 33
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=expected_media,
        option=None,
        radio_mode=False,
        start_item=expected_start_item,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


async def test_media_player_play_media_start_item_invalid(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that a start item that is not a single value is rejected."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                MusicAssistantServiceArgument.MEDIA_ID: "spotify://podcast/1234",
                MusicAssistantServiceArgument.START_ITEM: ["latest", "newest"],
            },
            blocking=True,
        )
    assert music_assistant_client.send_command.call_count == 0


@pytest.mark.parametrize("shuffle", [True, False])
async def test_media_player_play_media_shuffle(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    shuffle: bool,
) -> None:
    """Test that an explicit shuffle option is forwarded to the server's play_media command."""
    music_assistant_client.server_info.schema_version = 51
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://playlist/1234",
            MusicAssistantServiceArgument.SHUFFLE: shuffle,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://playlist/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=shuffle,
        start_from_beginning=False,
        start_position=None,
        require_schema=51,
    )


async def test_media_player_play_media_radio_mode_string(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that radio mode accepts a boolean string and rejects an invalid value."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    service_data = {
        TargetKey.ENTITY_ID: "media_player.test_player_1",
        MusicAssistantServiceArgument.MEDIA_ID: "spotify://playlist/1234",
    }

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_MEDIA,
            {**service_data, MusicAssistantServiceArgument.RADIO_MODE: "maybe"},
            blocking=True,
        )
    assert music_assistant_client.send_command.call_count == 0

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {**service_data, MusicAssistantServiceArgument.RADIO_MODE: "false"},
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args.kwargs["radio_mode"] is False


async def test_media_player_standard_play_media_default_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that the standard play_media action also defaults to the calling user."""
    music_assistant_client.server_info.schema_version = 44
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"

    user = MockUser(is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify://track/1234",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
        },
        blocking=True,
        context=Context(user_id=user.id),
    )
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id=mass_player_id,
        media=["spotify://track/1234"],
        option=None,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        user={"provider": "homeassistant", "user_id": user.id, "required": False},
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


@pytest.mark.parametrize(
    ("enqueue", "option"),
    [
        pytest.param("play", QueueOption.PLAY, id="play"),
        pytest.param("replace", QueueOption.REPLACE, id="replace"),
        pytest.param("add", QueueOption.ADD, id="add"),
        pytest.param("next", QueueOption.NEXT, id="next"),
    ],
)
async def test_media_player_standard_play_media_grouped_player(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    enqueue: str,
    option: QueueOption,
) -> None:
    """Test that play_media on a player that plays its group's queue targets that player."""
    music_assistant_client.server_info.schema_version = (
        PLAY_MEDIA_ROUTING_SCHEMA_VERSION
    )
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.players._players[
        "00:00:00:00:00:01"
    ].active_source = "test_group_player_1"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify://track/1234",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.ENQUEUE: enqueue,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id="00:00:00:00:00:01",
        media=["spotify://track/1234"],
        option=option,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


@pytest.mark.parametrize(
    ("enqueue", "option"),
    [
        pytest.param("play", QueueOption.PLAY, id="play"),
        pytest.param("replace", QueueOption.REPLACE, id="replace"),
        pytest.param("add", QueueOption.ADD, id="add"),
        pytest.param("next", QueueOption.NEXT, id="next"),
        pytest.param("replace_next", QueueOption.REPLACE_NEXT, id="replace_next"),
    ],
)
@pytest.mark.parametrize(
    ("radio_mode", "media"),
    [
        pytest.param(False, "spotify://track/1234", id="no_radio"),
        # the client sends radio mode as a radio playlist
        pytest.param(
            True, "radio_playlist://playlist/spotify://track/1234", id="radio"
        ),
    ],
)
async def test_media_player_play_media_action_grouped_player(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    enqueue: str,
    option: QueueOption,
    radio_mode: bool,
    media: str,
) -> None:
    """Test that the play_media action on a player that plays its group's queue targets that player."""
    music_assistant_client.server_info.schema_version = (
        PLAY_MEDIA_ROUTING_SCHEMA_VERSION
    )
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.players._players[
        "00:00:00:00:00:01"
    ].active_source = "test_group_player_1"

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MusicAssistantServiceArgument.MEDIA_ID: "spotify://track/1234",
            MusicAssistantServiceArgument.ENQUEUE: enqueue,
            MusicAssistantServiceArgument.RADIO_MODE: radio_mode,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/play_media",
        queue_id="00:00:00:00:00:01",
        media=[media],
        option=option,
        radio_mode=False,
        start_item=None,
        sort_by=None,
        sort_field=None,
        sort_direction=None,
        shuffle=None,
        start_from_beginning=False,
        start_position=None,
        require_schema=None,
    )


@pytest.mark.parametrize("enqueue", ["play", "add"])
async def test_media_player_play_media_ungrouped_player(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    enqueue: str,
) -> None:
    """Test that play_media on a player that plays its own queue targets that queue."""
    music_assistant_client.server_info.schema_version = (
        PLAY_MEDIA_ROUTING_SCHEMA_VERSION
    )
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify://track/1234",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.ENQUEUE: enqueue,
        },
        blocking=True,
    )
    assert (
        music_assistant_client.send_command.call_args.kwargs["queue_id"]
        == "00:00:00:00:00:01"
    )


@pytest.mark.parametrize("enqueue", ["play", "add"])
async def test_media_player_play_media_grouped_player_old_server(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    enqueue: str,
) -> None:
    """Test that play_media on a grouped player targets its group's queue on an older server."""
    music_assistant_client.server_info.schema_version = (
        PLAY_MEDIA_ROUTING_SCHEMA_VERSION - 1
    )
    music_assistant_client.music.verify_item_uri = AsyncMock(return_value=True)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.players._players[
        "00:00:00:00:00:01"
    ].active_source = "test_group_player_1"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify://track/1234",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.ENQUEUE: enqueue,
        },
        blocking=True,
    )
    assert (
        music_assistant_client.send_command.call_args.kwargs["queue_id"]
        == "test_group_player_1"
    )


async def test_media_player_play_announcement_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player play_announcement action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_ANNOUNCEMENT,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.URL: "http://blah.com/announcement.mp3",
            MusicAssistantServiceArgument.USE_PRE_ANNOUNCE: True,
            MusicAssistantServiceArgument.PRE_ANNOUNCE_URL: "http://blah.com/chime.mp3",
            MusicAssistantServiceArgument.ANNOUNCE_VOLUME: 50,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/play_announcement",
        require_schema=None,
        player_id=mass_player_id,
        url="http://blah.com/announcement.mp3",
        pre_announce=True,
        volume_level=50,
        pre_announce_url="http://blah.com/chime.mp3",
        message=None,
        tts_engine=None,
        language=None,
    )


async def test_media_player_play_announcement_use_pre_announce_string(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that use_pre_announce accepts a boolean string and rejects an invalid value."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    service_data = {
        TargetKey.ENTITY_ID: "media_player.test_player_1",
        MusicAssistantServiceArgument.URL: "http://blah.com/announcement.mp3",
    }

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_ANNOUNCEMENT,
            {
                **service_data,
                MusicAssistantServiceArgument.USE_PRE_ANNOUNCE: "maybe",
            },
            blocking=True,
        )
    assert music_assistant_client.send_command.call_count == 0

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_ANNOUNCEMENT,
        {
            **service_data,
            MusicAssistantServiceArgument.USE_PRE_ANNOUNCE: "false",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args.kwargs["pre_announce"] is False


@pytest.mark.parametrize(
    "tts_entity_id",
    [MOCK_TTS_ENTITY_ID, MOCK_SECOND_TTS_ENTITY_ID],
    ids=["default tts entity", "non-default tts entity"],
)
@pytest.mark.usefixtures("mock_tts_cache_dir", "tts_entities")
async def test_media_player_play_announcement_action_with_message(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    tts_entity_id: str,
) -> None:
    """Test media_player play_announcement action speaks a message with the given entity."""
    await async_process_ha_core_config(
        hass, {"internal_url": "http://example.local:8123"}
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_ANNOUNCEMENT,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.MESSAGE: "Dinner is ready!",
            MusicAssistantServiceArgument.TTS_ENTITY_ID: tts_entity_id,
            MusicAssistantServiceArgument.USE_PRE_ANNOUNCE: True,
            MusicAssistantServiceArgument.ANNOUNCE_VOLUME: 50,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    announcement_url = music_assistant_client.send_command.call_args.kwargs["url"]
    assert announcement_url.startswith("http://example.local:8123/api/tts_proxy/")
    stream = hass.data[DATA_TTS_MANAGER].token_to_stream[
        announcement_url.rsplit("/", 1)[-1]
    ]
    assert stream.engine == tts_entity_id
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/play_announcement",
        require_schema=None,
        player_id=mass_player_id,
        url=announcement_url,
        pre_announce=True,
        volume_level=50,
        pre_announce_url=None,
        message=None,
        tts_engine=None,
        language=None,
    )


@pytest.mark.usefixtures("mock_tts_cache_dir", "tts_entities")
async def test_media_player_play_announcement_action_with_language_and_options(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test play_announcement action speaks a message in the given language with options."""
    await async_process_ha_core_config(
        hass, {"internal_url": "http://example.local:8123"}
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.PLAY_ANNOUNCEMENT,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MusicAssistantServiceArgument.MESSAGE: "Guten Appetit!",
            MusicAssistantServiceArgument.TTS_ENTITY_ID: MOCK_TTS_ENTITY_ID,
            MusicAssistantServiceArgument.LANGUAGE: "de_DE",
            MusicAssistantServiceArgument.OPTIONS: {"voice": "alex"},
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    announcement_url = music_assistant_client.send_command.call_args.kwargs["url"]
    stream = hass.data[DATA_TTS_MANAGER].token_to_stream[
        announcement_url.rsplit("/", 1)[-1]
    ]
    assert stream.engine == MOCK_TTS_ENTITY_ID
    assert stream.language == "de_DE"
    assert stream.options == {"voice": "alex"}


@pytest.mark.parametrize(
    "announcement_data",
    [
        {},
        {
            MusicAssistantServiceArgument.URL: "http://blah.com/announcement.mp3",
            MusicAssistantServiceArgument.MESSAGE: "Dinner is ready!",
            MusicAssistantServiceArgument.TTS_ENTITY_ID: MOCK_TTS_ENTITY_ID,
        },
        {MusicAssistantServiceArgument.MESSAGE: "Dinner is ready!"},
        {
            MusicAssistantServiceArgument.URL: "http://blah.com/announcement.mp3",
            MusicAssistantServiceArgument.TTS_ENTITY_ID: MOCK_TTS_ENTITY_ID,
        },
        {
            MusicAssistantServiceArgument.MESSAGE: "Dinner is ready!",
            MusicAssistantServiceArgument.TTS_ENTITY_ID: "media_player.test_player_2",
        },
        {
            MusicAssistantServiceArgument.URL: "http://blah.com/announcement.mp3",
            MusicAssistantServiceArgument.LANGUAGE: "de_DE",
        },
        {
            MusicAssistantServiceArgument.URL: "http://blah.com/announcement.mp3",
            MusicAssistantServiceArgument.OPTIONS: {"voice": "alex"},
        },
    ],
    ids=[
        "neither url nor message",
        "both url and message",
        "message without tts entity",
        "tts entity without message",
        "entity outside the tts domain",
        "language without message",
        "options without message",
    ],
)
async def test_media_player_play_announcement_action_invalid_input(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    announcement_data: dict[str, Any],
) -> None:
    """Test play_announcement action requires either a url or a message with an entity."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_ANNOUNCEMENT,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                **announcement_data,
            },
            blocking=True,
        )
    assert music_assistant_client.send_command.call_count == 0


@pytest.mark.parametrize(
    "tts_entity_id",
    ["tts.does_not_exist", MOCK_TTS_ENTITY_ID],
    ids=["unknown tts entity", "unavailable tts entity"],
)
async def test_media_player_play_announcement_action_unusable_tts_entity(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    tts_entity_id: str,
) -> None:
    """Test play_announcement action reports a text-to-speech entity it cannot use."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    hass.states.async_set(MOCK_TTS_ENTITY_ID, STATE_UNAVAILABLE)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.PLAY_ANNOUNCEMENT,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                MusicAssistantServiceArgument.MESSAGE: "Dinner is ready!",
                MusicAssistantServiceArgument.TTS_ENTITY_ID: tts_entity_id,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "tts_entity_not_available"
    assert music_assistant_client.send_command.call_count == 0


async def test_media_player_transfer_queue_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player transfer_queu action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.TRANSFER_QUEUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.SOURCE_PLAYER: "media_player.my_super_test_player_2",
            MusicAssistantServiceArgument.AUTO_PLAY: True,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/transfer",
        source_queue_id="00:00:00:00:00:02",
        target_queue_id="00:00:00:00:00:01",
        auto_play=True,
        require_schema=25,
    )
    # test again with invalid source player
    music_assistant_client.send_command.reset_mock()
    with pytest.raises(HomeAssistantError, match="Source player not available."):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.TRANSFER_QUEUE,
            {
                TargetKey.ENTITY_ID: entity_id,
                MusicAssistantServiceArgument.SOURCE_PLAYER: "media_player.blah_blah",
            },
            blocking=True,
        )
    # test again with no source player specified (which picks first playing playerqueue)
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.TRANSFER_QUEUE,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/transfer",
        source_queue_id="test_group_player_1",
        target_queue_id="00:00:00:00:00:01",
        auto_play=None,
        require_schema=25,
    )


async def test_media_player_transfer_queue_auto_play_string(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that auto_play accepts a boolean string and rejects an invalid value."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    service_data = {
        TargetKey.ENTITY_ID: "media_player.test_player_1",
        MusicAssistantServiceArgument.SOURCE_PLAYER: (
            "media_player.my_super_test_player_2"
        ),
    }

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.TRANSFER_QUEUE,
            {**service_data, MusicAssistantServiceArgument.AUTO_PLAY: "maybe"},
            blocking=True,
        )
    assert music_assistant_client.send_command.call_count == 0

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.TRANSFER_QUEUE,
        {**service_data, MusicAssistantServiceArgument.AUTO_PLAY: "false"},
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args.kwargs["auto_play"] is False


async def test_media_player_get_queue_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test media_player get_queue action."""
    # even a calling user on a current server keeps a call without a limit cache-only
    music_assistant_client.server_info.schema_version = 101
    await setup_integration_from_fixtures(hass, music_assistant_client)
    user = MockUser(is_owner=True).add_to_hass(hass)
    entity_id = "media_player.test_group_player_1"
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_QUEUE,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
        return_response=True,
        context=Context(user_id=user.id),
    )
    # no call is made, this info comes from the cached queue data
    assert music_assistant_client.send_command.call_count == 0
    assert response == snapshot(exclude=paths(f"{entity_id}.elapsed_time"))


async def test_media_player_get_queue_action_items(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test media_player get_queue action returns the requested queue items."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    queue = next(
        queue
        for queue in load_and_parse_fixture("player_queues")
        if queue["queue_id"] == "test_group_player_1"
    )
    music_assistant_client.send_command.return_value = [
        queue["current_item"],
        queue["next_item"],
    ]
    entity_id = "media_player.test_group_player_1"
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_QUEUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            MusicAssistantServiceArgument.LIMIT: 2,
            MusicAssistantServiceArgument.OFFSET: 25,
        },
        blocking=True,
        return_response=True,
    )
    # the queue details come from the cached queue data, only its items are requested
    assert music_assistant_client.send_command.call_args == call(
        "player_queues/items",
        queue_id="test_group_player_1",
        limit=2,
        offset=25,
        require_schema=None,
    )
    assert response == snapshot(exclude=paths(f"{entity_id}.elapsed_time"))


@pytest.mark.parametrize(
    ("schema_version", "extra_data", "expected_user", "expected_schema"),
    [
        pytest.param(
            101,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            "john",
            101,
            id="given_user",
        ),
        pytest.param(
            101,
            {},
            {"provider": "homeassistant", "user_id": "ha_user_1", "required": False},
            101,
            id="calling_user",
        ),
        pytest.param(
            100,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            "john",
            101,
            id="given_user_older_server",
        ),
        pytest.param(100, {}, None, None, id="older_server"),
    ],
)
async def test_media_player_get_queue_action_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    schema_version: int,
    extra_data: dict[str, Any],
    expected_user: str | dict[str, Any] | None,
    expected_schema: int | None,
) -> None:
    """Test the queue items are requested as a user only where the server supports it."""
    music_assistant_client.server_info.schema_version = schema_version
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.return_value = []
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_QUEUE,
        {
            TargetKey.ENTITY_ID: "media_player.test_group_player_1",
            MusicAssistantServiceArgument.LIMIT: 5,
        }
        | extra_data,
        blocking=True,
        return_response=True,
        context=Context(user_id="ha_user_1"),
    )
    sent = music_assistant_client.send_command.call_args.kwargs
    assert sent.get("user") == expected_user
    assert sent["require_schema"] == expected_schema


async def test_media_player_get_queue_action_older_server(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test get_queue as a given user on a server that can't act as a user."""
    music_assistant_client.server_info.schema_version = 100
    music_assistant_client.send_command.side_effect = InvalidServerVersion(
        "Command requires schema 101"
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.GET_QUEUE,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.LIMIT: 5,
                MusicAssistantServiceArgument.USERNAME: "john",
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "server_too_old"


async def test_media_player_get_queue_action_no_active_queue(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test get_queue raises a translated error when the player has no active queue."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.player_queues._queues.pop("test_group_player_1")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.GET_QUEUE,
            {TargetKey.ENTITY_ID: "media_player.test_group_player_1"},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "no_active_queue"


async def test_media_player_get_queue_action_offset_without_limit(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test get_queue refuses an offset without a limit instead of ignoring it."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.GET_QUEUE,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.OFFSET: 10,
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "offset_needs_limit"
    music_assistant_client.send_command.assert_not_called()


async def test_media_player_select_source_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity select source action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.SOURCE: "Line-In",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/select_source", player_id=mass_player_id, source="linein"
    )


@pytest.mark.parametrize(
    ("owner_player_id", "source_name"),
    [
        pytest.param(
            "00:00:00:00:00:02", "Line-In (My Super Test Player 2)", id="known_owner"
        ),
        pytest.param("unknown_player", "Line-In (unknown_player)", id="unknown_owner"),
    ],
)
async def test_media_player_same_named_sources(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    owner_player_id: str,
    source_name: str,
) -> None:
    """Test another player's source named like one of the player's own sources."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    source_id = f"linein@{owner_player_id}"
    player = music_assistant_client.players._players[mass_player_id]
    player.source_list.append(
        PlayerSource(id=source_id, name="Line-In", owner_player_id=owner_player_id)
    )
    player.active_source = source_id
    player.powered = True

    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_UPDATED, mass_player_id
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "Music Assistant Queue",
        "Line-In",
        source_name,
    ]
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == source_name

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.SOURCE: source_name,
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/select_source", player_id=mass_player_id, source=source_id
    )


async def test_media_player_select_sound_mode_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test media_player entity select sound mode action."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOUND_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.SOUND_MODE: "munich_translation",
        },
        blocking=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/select_sound_mode",
        player_id=mass_player_id,
        sound_mode="munich_id",
    )


async def test_passive_sound_mode_ignored(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Verify, that a passive sound mode is ignored."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    passive_sound_mode_translation_key = "passive_sound_mode_translation"
    active_sound_mode_translation_key = "munich_translation"
    state = hass.states.get(entity_id)
    assert state
    sound_modes = state.attributes["sound_mode_list"]
    assert active_sound_mode_translation_key in sound_modes
    assert passive_sound_mode_translation_key not in sound_modes


async def test_media_player_supported_features(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test if media_player entity supported features are cortrectly (re)mapped."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    mass_player_id = "00:00:00:00:00:01"
    state = hass.states.get(entity_id)
    assert state
    expected_features = (
        MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.SHUFFLE_SET
        | MediaPlayerEntityFeature.REPEAT_SET
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.CLEAR_PLAYLIST
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.MEDIA_ENQUEUE
        | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.GROUPING
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.SEARCH_MEDIA
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.SELECT_SOUND_MODE
    )
    assert state.attributes["supported_features"] == expected_features
    # remove power control capability from player, trigger subscription callback
    # and check if the supported features got updated
    music_assistant_client.players._players[
        mass_player_id
    ].power_control = PLAYER_CONTROL_NONE
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_CONFIG_UPDATED, mass_player_id
    )
    expected_features &= ~MediaPlayerEntityFeature.TURN_ON
    expected_features &= ~MediaPlayerEntityFeature.TURN_OFF
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] == expected_features

    # remove volume control capability from player, trigger subscription callback
    # and check if the supported features got updated
    music_assistant_client.players._players[
        mass_player_id
    ].volume_control = PLAYER_CONTROL_NONE
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_CONFIG_UPDATED, mass_player_id
    )
    expected_features &= ~MediaPlayerEntityFeature.VOLUME_SET
    expected_features &= ~MediaPlayerEntityFeature.VOLUME_STEP
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] == expected_features

    # remove mute control capability from player, trigger subscription callback
    # and check if the supported features got updated
    music_assistant_client.players._players[
        mass_player_id
    ].mute_control = PLAYER_CONTROL_NONE
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_CONFIG_UPDATED, mass_player_id
    )
    expected_features &= ~MediaPlayerEntityFeature.VOLUME_MUTE
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] == expected_features

    # remove grouping capability from player, trigger subscription callback
    # and check if the supported features got updated
    music_assistant_client.players._players[mass_player_id].supported_features.remove(
        PlayerFeature.SET_MEMBERS
    )
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_CONFIG_UPDATED, mass_player_id
    )
    expected_features &= ~MediaPlayerEntityFeature.GROUPING
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] == expected_features


async def test_media_image_prefers_current_media(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test entity_picture prefers current_media.image_url over queue."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_group_player_1"
    mass_player_id = "test_group_player_1"

    # The group player has a queue with current_item (which has a static image)
    # and current_media. Set current_media.image_url to a dynamic stream art URL.
    stream_art_url = "https://img.radioparadise.com/covers/l/19806.jpg"
    player = music_assistant_client.players._players[mass_player_id]
    player.current_media = PlayerMedia(
        uri=player.current_media.uri,
        title="Lay It Down",
        artist="Cowboy Junkies",
        image_url=stream_art_url,
    )

    # Also set up get_media_item_image_url to return a static logo URL
    # so we can verify it's NOT used when current_media has an image
    static_logo_url = "https://example.com/station_logo.png"
    music_assistant_client.get_media_item_image_url = MagicMock(
        return_value=static_logo_url
    )

    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_UPDATED, mass_player_id
    )
    state = hass.states.get(entity_id)
    assert state
    # Should use the dynamic stream art, not the static logo
    assert state.attributes["entity_picture"] == stream_art_url
    # Static queue image path should not have been consulted
    music_assistant_client.get_media_item_image_url.assert_not_called()


async def test_media_image_falls_back_to_queue_item(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test entity_picture falls back to queue image when none."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_group_player_1"
    mass_player_id = "test_group_player_1"

    # Set current_media with no image_url
    player = music_assistant_client.players._players[mass_player_id]
    player.current_media = PlayerMedia(
        uri=player.current_media.uri,
        title="Some Track",
        image_url=None,
    )

    # Set up get_media_item_image_url to return a static image
    static_image_url = "https://example.com/album_art.jpg"
    music_assistant_client.get_media_item_image_url = MagicMock(
        return_value=static_image_url
    )

    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_UPDATED, mass_player_id
    )
    state = hass.states.get(entity_id)
    assert state
    # Should fall back to the static queue item image
    assert state.attributes["entity_picture"] == static_image_url
    # Verify the fallback path was actually taken
    music_assistant_client.get_media_item_image_url.assert_called_once()


@pytest.mark.parametrize(
    ("user_id", "expected_user"),
    [
        pytest.param(
            MOCK_USER_ID,
            LinkedUser(
                provider=AuthProviderType.HOME_ASSISTANT,
                user_id=MOCK_USER_ID,
                required=False,
            ),
            id="calling user",
        ),
        pytest.param(None, None, id="no calling user"),
    ],
)
async def test_search_media_acts_as_calling_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    user_id: str | None,
    expected_user: LinkedUser | None,
) -> None:
    """Test that a search is performed on behalf of the user that asked for it."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id=MOCK_USER_ID, is_owner=True).add_to_hass(hass)

    with patch.object(
        music_assistant_client.music, "search", return_value=SearchResults()
    ) as search:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SEARCH_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                MediaPlayerServiceArgument.SEARCH_QUERY: "nina chuba",
            },
            blocking=True,
            return_response=True,
            context=Context(user_id=user_id),
        )

    assert search.call_args.kwargs["user"] == expected_user


@pytest.mark.parametrize(
    (
        "request_url",
        "external_url",
        "remote",
        "cloud",
        "forwarded_headers",
        "artwork_base",
        "expected_prefix",
    ),
    [
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "https://music.example.org",
            "https://music.example.org/",
            id="internal-only",
        ),
        pytest.param(
            "https://ha.example.org",
            "https://remote.example.org",
            "192.168.1.20",
            False,
            {},
            "https://music.example.org",
            "https://music.example.org/",
            id="distinct",
        ),
        pytest.param(
            "https://ha.example.org",
            "https://ha.example.org:8443",
            "fd00::1",
            False,
            {},
            "https://music.example.org",
            "https://music.example.org/",
            id="other-port",
        ),
        pytest.param(
            "https://ha.example.org",
            "https://ha.example.org",
            "192.168.1.20",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="shared",
        ),
        pytest.param(
            "https://ha.example.org",
            "https://ha.example.org:443/",
            "192.168.1.20",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="default-port",
        ),
        pytest.param(
            "http://localhost:8123",
            "https://remote.example.org",
            "127.0.0.1",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="loopback-client",
        ),
        pytest.param(
            "http://localhost:8123",
            None,
            "127.0.0.1",
            False,
            {},
            "http://192.168.1.30:8095",
            "/api/media_player_proxy/",
            id="loopback-client-http-artwork",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "::1",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="ipv6-loopback-client",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "::ffff:127.0.0.1",
            False,
            {"X-Forwarded-Proto": "https"},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="mapped-loopback-client",
        ),
        pytest.param(
            "http://localhost:8123",
            "https://remote.example.org",
            "203.0.113.42",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="forwarded-remote",
        ),
        pytest.param(
            "http://localhost:8123",
            None,
            "2001:db8::42",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="forwarded-no-external-url",
        ),
        pytest.param(
            "http://localhost:8123",
            None,
            "192.168.1.20",
            True,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="cloud",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            None,
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="missing-address",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "unknown",
            False,
            {},
            "https://music.example.org",
            "/api/media_player_proxy/",
            id="invalid-address",
        ),
        pytest.param(
            "http://localhost:8123",
            None,
            "192.168.1.20",
            False,
            {},
            "http://192.168.1.30:8095",
            "http://192.168.1.30:8095/",
            id="direct-http",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "http://192.168.1.30:8095",
            "/api/media_player_proxy/",
            id="mixed-content",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "https://localhost:8095",
            "/api/media_player_proxy/",
            id="localhost-artwork",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "https://music.localhost.:8095",
            "/api/media_player_proxy/",
            id="localhost-subdomain",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "https://127.0.0.2:8095",
            "/api/media_player_proxy/",
            id="ipv4-loopback",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "https://[::1]:8095",
            "/api/media_player_proxy/",
            id="ipv6-loopback",
        ),
        pytest.param(
            "https://ha.example.org",
            None,
            "192.168.1.20",
            False,
            {},
            "https://[::ffff:127.0.0.1]:8095",
            "/api/media_player_proxy/",
            id="mapped-loopback",
        ),
        pytest.param(
            "http://ha.example.org:443",
            None,
            "192.168.1.20",
            False,
            {"X-Forwarded-For": "192.168.1.20"},
            "http://192.168.1.30:8095",
            "/api/media_player_proxy/",
            id="unknown-forwarded-scheme",
        ),
        pytest.param(
            "http://localhost:8123",
            None,
            "192.168.1.20",
            False,
            {"X-Forwarded-For": "192.168.1.20", "X-Forwarded-Proto": "http"},
            "http://192.168.1.30:8095",
            "http://192.168.1.30:8095/",
            id="forwarded-http",
        ),
        pytest.param(
            "http://ha.example.org:443",
            None,
            "192.168.1.20",
            False,
            {"X-Forwarded-For": "192.168.1.20"},
            "https://music.example.org",
            "https://music.example.org/",
            id="forwarded-secure-artwork",
        ),
    ],
)
async def test_internal_thumbnails(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
    request_url: str,
    external_url: str | None,
    remote: str | None,
    cloud: bool,
    forwarded_headers: dict[str, str],
    artwork_base: str,
    expected_prefix: str,
) -> None:
    """Test direct artwork is limited to unambiguous internal requests."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.server_info.base_url = artwork_base
    artwork = f"{artwork_base}/imageproxy/cover?size=0"
    tracks = create_library_tracks_from_fixture()[:1]
    music_assistant_client.music.get_library_tracks.return_value = tracks
    music_assistant_client.get_media_item_image_url.return_value = artwork
    hass.config.api = MagicMock(use_ssl=False, port=8123, local_ip="192.168.1.10")
    hass.config.internal_url = "https://ha.example.org"
    hass.config.external_url = external_url
    url = URL(request_url)
    request = MagicMock(
        headers={"Host": url.raw_authority, **forwarded_headers}, url=url, remote=remote
    )
    ws = await hass_ws_client(hass)
    with (
        patch("homeassistant.helpers.http.current_request") as current_request,
        patch("homeassistant.helpers.network.is_cloud_connection", return_value=cloud),
        patch.object(
            music_assistant_client.music,
            "search",
            return_value=SearchResults(tracks=tracks),
        ),
    ):
        current_request.get.return_value = request
        await ws.send_json_auto_id(
            {
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player_1",
                "media_content_type": DOMAIN,
                "media_content_id": "tracks",
            }
        )
        browse = await ws.receive_json()
        await ws.send_json_auto_id(
            {
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player_1",
                "search_query": "test",
            }
        )
        search = await ws.receive_json()

    assert browse["success"]
    assert search["success"]
    assert browse["result"]["children"][0]["thumbnail"].startswith(expected_prefix)
    assert search["result"]["result"][0]["thumbnail"].startswith(expected_prefix)


@patch(
    "homeassistant.helpers.network.is_internal_request", MagicMock(return_value=False)
)
async def test_concurrent_browse_thumbnails(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a slow cover still loads while other thumbnails fill the media grid."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    # Request more covers than the shared 16-entry now-playing cache can hold.
    base_url = music_assistant_client.server_info.base_url
    artwork = [f"{base_url}/imageproxy/cover{i}?size=0" for i in range(17)]
    track = create_library_tracks_from_fixture()[0]
    tracks = [track] * len(artwork)
    music_assistant_client.music.get_library_tracks.return_value = tracks
    music_assistant_client.get_media_item_image_url.side_effect = artwork
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player_1",
            "media_content_type": DOMAIN,
            "media_content_id": "tracks",
        }
    )
    msg = await ws.receive_json()
    assert msg["success"]
    thumbnails = [item["thumbnail"] for item in msg["result"]["children"]]
    assert len(set(thumbnails)) == len(artwork)
    assert thumbnails[0].startswith(
        "/api/media_player_proxy/media_player.test_player_1/browse_media/"
    )
    assert "cover0" not in thumbnails[0]

    started = asyncio.Event()
    release = asyncio.Event()

    headers = {"Content-Type": "image/png"}

    async def slow_cover(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        started.set()
        await release.wait()
        return AiohttpClientMockResponse(
            method, url, response=b"first", headers=headers
        )

    aioclient_mock.get(artwork[0], side_effect=slow_cover)
    for url in artwork[1:]:
        aioclient_mock.get(url, content=b"cover", headers=headers)

    client = await hass_client()
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        pending = group.create_task(client.get(thumbnails[0]))
        await started.wait()
        for thumbnail in thumbnails[1:]:
            response = await client.get(thumbnail)
            assert response.status == 200
            assert await response.read() == b"cover"
        release.set()

    response = pending.result()
    assert response.status == 200
    assert response.content_type == "image/png"
    assert await response.read() == b"first"

    response = await client.get(
        "/api/media_player_proxy/media_player.test_player_1/browse_media/music/unknown"
    )
    assert response.status == 404


@patch(
    "homeassistant.helpers.network.is_internal_request", MagicMock(return_value=False)
)
@pytest.mark.parametrize(
    (
        "schema_version",
        "proxy_id",
        "expected_path",
        "upstream_status",
        "expected_status",
        "expected_body",
    ),
    [
        pytest.param(
            31,
            "a" * 64,
            f"/imageproxy/{'a' * 64}?size=0",
            200,
            200,
            b"cover",
            id="image-id",
        ),
        pytest.param(
            30,
            None,
            "/imageproxy?path=Album%2520Art/cover.jpg&provider=filesystem&size=0",
            200,
            200,
            b"cover",
            id="legacy-path",
        ),
        pytest.param(
            31,
            None,
            "/imageproxy?path=Album%2520Art/cover.jpg&provider=filesystem&size=0",
            400,
            404,
            b"",
            id="missing-image-id-legacy-path-rejected",
        ),
    ],
)
async def test_browse_artwork_url_formats(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    schema_version: int,
    proxy_id: str | None,
    expected_path: str,
    upstream_status: int,
    expected_status: int,
    expected_body: bytes,
) -> None:
    """Preserve the client's artwork path and query on the configured endpoint."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.server_info.schema_version = schema_version
    music_assistant_client.server_info.base_url = "https://advertised.example.org/ma"
    music_assistant_client.server_url = "http://ma.local:8095/music/ws"
    image = MediaItemImage(
        type=ImageType.THUMB,
        path="Album Art/cover.jpg",
        provider="filesystem",
        proxy_id=proxy_id,
    )
    music_assistant_client.get_media_item_image_url.return_value = (
        MusicAssistantClient.get_image_url(music_assistant_client, image)
    )
    music_assistant_client.music.get_library_tracks.return_value = (
        create_library_tracks_from_fixture()[:1]
    )
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player_1",
            "media_content_type": DOMAIN,
            "media_content_id": "tracks",
        }
    )
    msg = await ws.receive_json()
    assert msg["success"]
    thumbnail = msg["result"]["children"][0]["thumbnail"]
    assert thumbnail.startswith("/api/media_player_proxy/")

    expected_url = f"http://ma.local:8095/music{expected_path}"
    aioclient_mock.get(
        expected_url,
        status=upstream_status,
        content=b"cover",
        headers={"Content-Type": "image/png"},
    )
    client = await hass_client()
    response = await client.get(thumbnail)
    assert str(aioclient_mock.mock_calls[-1][1]) == expected_url
    assert response.status == expected_status
    assert await response.read() == expected_body


@patch(
    "homeassistant.helpers.network.is_internal_request", MagicMock(return_value=False)
)
@pytest.mark.parametrize(
    ("upstream_status", "content_length", "error", "expected_status", "expected_body"),
    [
        pytest.param(200, "5", None, 200, b"cover", id="configured-https"),
        pytest.param(200, "10", None, 404, b"", id="truncated"),
        pytest.param(302, "5", None, 404, b"", id="no-redirect"),
        pytest.param(200, "5", TimeoutError(), 404, b"", id="timeout"),
    ],
)
async def test_search_thumbnails(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    upstream_status: int,
    content_length: str,
    error: Exception | None,
    expected_status: int,
    expected_body: bytes,
) -> None:
    """Test search proxies only Music Assistant artwork."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.server_url = "https://ma.local:8095/music/"
    public = "https://example.com/imageproxy/public"
    music_assistant_client.get_media_item_image_url.side_effect = [
        f"{music_assistant_client.server_info.base_url}/imageproxy?path=cover&size=0",
        public,
        None,
    ]
    ws = await hass_ws_client(hass)
    with patch.object(
        music_assistant_client.music,
        "search",
        return_value=SearchResults(tracks=create_library_tracks_from_fixture()[:3]),
    ):
        await ws.send_json_auto_id(
            {
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player_1",
                "search_query": "test",
            }
        )
        msg = await ws.receive_json()

    assert msg["success"]
    local, remote, missing = msg["result"]["result"]
    assert local["thumbnail"].startswith("/api/media_player_proxy/")
    assert remote["thumbnail"] == public
    assert missing["thumbnail"] is None

    # The advertised host can be unreachable from Home Assistant.
    aioclient_mock.get(
        "https://ma.local:8095/music/imageproxy?path=cover&size=0",
        content=b"cover",
        status=upstream_status,
        exc=error,
        headers={
            "Content-Type": "image/png",
            "Content-Length": content_length,
            "Location": public,
        },
    )
    client = await hass_client()
    session = async_get_clientsession(hass, verify_ssl=False)
    with patch.object(session, "get", wraps=session.get) as get:
        response = await client.get(local["thumbnail"])
    assert response.status == expected_status
    assert await response.read() == expected_body
    get.assert_called_once()
    assert get.call_args.kwargs["allow_redirects"] is False


async def test_websocket_search_media_acts_as_calling_user(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    music_assistant_client: MagicMock,
) -> None:
    """Test that a UI search does not run as the user of a previous service call."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id=MOCK_USER_ID, is_owner=True).add_to_hass(hass)
    client = await hass_ws_client(hass)

    with patch.object(
        music_assistant_client.music, "search", return_value=SearchResults()
    ) as search:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SEARCH_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                MediaPlayerServiceArgument.SEARCH_QUERY: "artist a",
            },
            blocking=True,
            return_response=True,
            context=Context(user_id=MOCK_USER_ID),
        )
        await client.send_json_auto_id(
            {
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player_1",
                "search_query": "artist a",
            }
        )
        msg = await client.receive_json()

    assert msg["success"]
    assert search.call_args.kwargs["user"] == LinkedUser(
        provider=AuthProviderType.HOME_ASSISTANT,
        user_id=hass_admin_user.id,
        required=False,
    )


@pytest.mark.parametrize(
    ("schema_version", "extra_data", "expected_user", "expected_schema"),
    [
        pytest.param(
            101,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            "john",
            101,
            id="given_user",
        ),
        pytest.param(
            101,
            {},
            {"provider": "homeassistant", "user_id": "ha_user_1", "required": False},
            101,
            id="calling_user",
        ),
        pytest.param(
            100,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            "john",
            101,
            id="given_user_older_server",
        ),
        pytest.param(100, {}, None, None, id="older_server"),
    ],
)
@pytest.mark.parametrize(
    ("service", "command", "item_kwarg"),
    [
        pytest.param(
            MusicAssistantService.PLAY_QUEUE_ITEM,
            "player_queues/play_index",
            "index",
            id="play_queue_item",
        ),
        pytest.param(
            MusicAssistantService.REMOVE_QUEUE_ITEM,
            "player_queues/delete_item",
            "item_id_or_index",
            id="remove_queue_item",
        ),
    ],
)
async def test_media_player_queue_item_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    service: MusicAssistantService,
    command: str,
    item_kwarg: str,
    schema_version: int,
    extra_data: dict[str, Any],
    expected_user: str | dict[str, Any] | None,
    expected_schema: int | None,
) -> None:
    """Test a queue item action runs on the active queue as a user where the server supports it."""
    music_assistant_client.server_info.schema_version = schema_version
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "media_player.test_group_player_1",
            MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
        }
        | extra_data,
        blocking=True,
        context=Context(user_id="ha_user_1"),
    )
    sent = music_assistant_client.send_command.call_args
    assert sent.args == (command,)
    assert sent.kwargs["queue_id"] == "test_group_player_1"
    assert sent.kwargs[item_kwarg] == "queue_item_1"
    assert sent.kwargs.get("user") == expected_user
    assert sent.kwargs["require_schema"] == expected_schema


@pytest.mark.parametrize(
    "service",
    [MusicAssistantService.PLAY_QUEUE_ITEM, MusicAssistantService.REMOVE_QUEUE_ITEM],
)
async def test_media_player_queue_item_action_older_server(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    service: MusicAssistantService,
) -> None:
    """Test a queue item action as a given user on a server that can't act as a user."""
    music_assistant_client.server_info.schema_version = 100
    music_assistant_client.send_command.side_effect = InvalidServerVersion(
        "Command requires schema 101"
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
                MusicAssistantServiceArgument.USERNAME: "john",
            },
            blocking=True,
        )
    assert err.value.translation_key == "server_too_old"


@pytest.mark.parametrize(
    "service",
    [MusicAssistantService.PLAY_QUEUE_ITEM, MusicAssistantService.REMOVE_QUEUE_ITEM],
)
async def test_media_player_queue_item_action_no_active_queue(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    service: MusicAssistantService,
) -> None:
    """Test a queue item action raises a translated error without an active queue."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.player_queues._queues.pop("test_group_player_1")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
            },
            blocking=True,
        )
    assert err.value.translation_key == "no_active_queue"


CALLING_USER = {"provider": "homeassistant", "user_id": "ha_user_1", "required": False}


@pytest.mark.parametrize(
    ("schema_version", "service_data", "expected_kwargs"),
    [
        pytest.param(
            117,
            {MusicAssistantServiceArgument.DURATION: "00:30:00"},
            {"seconds": 1800, "require_schema": 117, "user": CALLING_USER},
            id="duration_calling_user",
        ),
        pytest.param(
            117,
            {
                MusicAssistantServiceArgument.DURATION: "00:30:00",
                MusicAssistantServiceArgument.USERNAME: "john",
            },
            {"seconds": 1800, "require_schema": 117, "user": "john"},
            id="duration_given_user",
        ),
        pytest.param(
            117,
            {MusicAssistantServiceArgument.MODE: "end_of_chapter"},
            {
                "seconds": None,
                "mode": "end_of_chapter",
                "require_schema": 117,
                "user": CALLING_USER,
            },
            id="end_of_chapter_calling_user",
        ),
        pytest.param(
            105,
            {MusicAssistantServiceArgument.DURATION: "00:30:00"},
            {"seconds": 1800, "require_schema": None},
            id="duration_older_server",
        ),
        pytest.param(
            105,
            {MusicAssistantServiceArgument.MODE: "end_of_item"},
            {"seconds": None, "mode": "end_of_item", "require_schema": 105},
            id="end_of_item_older_server",
        ),
    ],
)
async def test_media_player_set_sleep_timer_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    schema_version: int,
    service_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test set_sleep_timer sends the mode and acts as a user where the server supports it."""
    music_assistant_client.server_info.schema_version = schema_version
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.return_value = 1767225600.0
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.SET_SLEEP_TIMER,
        {TargetKey.ENTITY_ID: "media_player.test_player_1"} | service_data,
        blocking=True,
        context=Context(user_id="ha_user_1"),
    )
    assert music_assistant_client.send_command.call_args == call(
        "players/sleep_timer/set", player_id="00:00:00:00:00:01", **expected_kwargs
    )


@pytest.mark.parametrize(
    ("service_data", "expected_error"),
    [
        pytest.param({}, "sleep_timer_duration_required", id="duration_missing"),
        pytest.param(
            {
                MusicAssistantServiceArgument.MODE: "end_of_item",
                MusicAssistantServiceArgument.DURATION: "00:30:00",
            },
            "sleep_timer_duration_not_allowed",
            id="duration_with_end_of_item",
        ),
    ],
)
async def test_media_player_set_sleep_timer_action_invalid_duration(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    service_data: dict[str, Any],
    expected_error: str,
) -> None:
    """Test set_sleep_timer takes a duration only for the duration mode."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.SET_SLEEP_TIMER,
            {TargetKey.ENTITY_ID: "media_player.test_player_1"} | service_data,
            blocking=True,
        )
    assert err.value.translation_key == expected_error


@pytest.mark.parametrize(
    "duration",
    [
        pytest.param("00:00:00", id="zero"),
        pytest.param({"milliseconds": 500}, id="below_one_second"),
    ],
)
async def test_media_player_set_sleep_timer_action_too_short(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    duration: str | dict[str, int],
) -> None:
    """Test set_sleep_timer rejects a duration below one second."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.SET_SLEEP_TIMER,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                MusicAssistantServiceArgument.DURATION: duration,
            },
            blocking=True,
        )
    assert not music_assistant_client.send_command.called


async def test_media_player_set_sleep_timer_action_older_server(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test set_sleep_timer as a given user on a server that can't act as a user."""
    music_assistant_client.server_info.schema_version = 105
    music_assistant_client.send_command.side_effect = InvalidServerVersion(
        "Command requires schema 117"
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.SET_SLEEP_TIMER,
            {
                TargetKey.ENTITY_ID: "media_player.test_player_1",
                MusicAssistantServiceArgument.DURATION: "00:30:00",
                MusicAssistantServiceArgument.USERNAME: "john",
            },
            blocking=True,
        )
    assert err.value.translation_key == "server_too_old"


@pytest.mark.parametrize(
    ("schema_version", "extra_data", "expected_kwargs"),
    [
        pytest.param(
            117,
            {},
            {"require_schema": 117, "user": CALLING_USER},
            id="calling_user",
        ),
        pytest.param(
            117,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            {"require_schema": 117, "user": "john"},
            id="given_user",
        ),
        pytest.param(105, {}, {"require_schema": None}, id="older_server"),
    ],
)
async def test_media_player_clear_sleep_timer_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    schema_version: int,
    extra_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test clear_sleep_timer acts as a user where the server supports it."""
    music_assistant_client.server_info.schema_version = schema_version
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.CLEAR_SLEEP_TIMER,
        {TargetKey.ENTITY_ID: "media_player.test_player_1"} | extra_data,
        blocking=True,
        context=Context(user_id="ha_user_1"),
    )
    assert music_assistant_client.send_command.call_args == call(
        "players/sleep_timer/clear", player_id="00:00:00:00:00:01", **expected_kwargs
    )


@pytest.mark.parametrize(
    ("schema_version", "extra_data", "expected_user", "expected_schema"),
    [
        pytest.param(
            101,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            "john",
            101,
            id="given_user",
        ),
        pytest.param(
            101,
            {},
            {"provider": "homeassistant", "user_id": "ha_user_1", "required": False},
            101,
            id="calling_user",
        ),
        pytest.param(
            100,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            "john",
            101,
            id="given_user_older_server",
        ),
        pytest.param(100, {}, None, None, id="older_server"),
    ],
)
async def test_media_player_move_queue_item_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    schema_version: int,
    extra_data: dict[str, Any],
    expected_user: str | dict[str, Any] | None,
    expected_schema: int | None,
) -> None:
    """Test move_queue_item runs on the active queue as a user where the server supports it."""
    music_assistant_client.server_info.schema_version = schema_version
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.MOVE_QUEUE_ITEM,
        {
            TargetKey.ENTITY_ID: "media_player.test_group_player_1",
            MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
            MusicAssistantServiceArgument.SHIFT: -1,
        }
        | extra_data,
        blocking=True,
        context=Context(user_id="ha_user_1"),
    )
    sent = music_assistant_client.send_command.call_args
    assert sent.args == ("player_queues/move_item",)
    assert sent.kwargs["queue_id"] == "test_group_player_1"
    assert sent.kwargs["queue_item_id"] == "queue_item_1"
    assert sent.kwargs["pos_shift"] == -1
    assert sent.kwargs.get("user") == expected_user
    assert sent.kwargs["require_schema"] == expected_schema


@pytest.mark.parametrize(
    ("position_data", "expected_pos_shifts"),
    [
        pytest.param({MusicAssistantServiceArgument.SHIFT: 2}, [2], id="shift"),
        pytest.param(
            {MusicAssistantServiceArgument.PLAY_NEXT: True}, [0], id="play_next"
        ),
        pytest.param({MusicAssistantServiceArgument.SHIFT: 0}, [], id="zero_shift"),
        pytest.param(
            {MusicAssistantServiceArgument.PLAY_NEXT: False}, [], id="no_play_next"
        ),
    ],
)
async def test_media_player_move_queue_item_action_position(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    position_data: dict[str, Any],
    expected_pos_shifts: list[int],
) -> None:
    """Test move_queue_item moves by the shift, to play next, or leaves the item."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.MOVE_QUEUE_ITEM,
        {
            TargetKey.ENTITY_ID: "media_player.test_group_player_1",
            MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
        }
        | position_data,
        blocking=True,
    )
    sent_pos_shifts = [
        sent.kwargs["pos_shift"]
        for sent in music_assistant_client.send_command.call_args_list
        if sent.args == ("player_queues/move_item",)
    ]
    assert sent_pos_shifts == expected_pos_shifts


@pytest.mark.parametrize(
    "position_data",
    [
        pytest.param({}, id="neither"),
        pytest.param(
            {
                MusicAssistantServiceArgument.SHIFT: 1,
                MusicAssistantServiceArgument.PLAY_NEXT: True,
            },
            id="both",
        ),
    ],
)
async def test_media_player_move_queue_item_action_invalid_position(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    position_data: dict[str, Any],
) -> None:
    """Test move_queue_item needs exactly one of shift and play next."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.MOVE_QUEUE_ITEM,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
            }
            | position_data,
            blocking=True,
        )


async def test_media_player_move_queue_item_action_older_server(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test move_queue_item as a given user on a server that can't act as a user."""
    music_assistant_client.server_info.schema_version = 100
    music_assistant_client.send_command.side_effect = InvalidServerVersion(
        "Command requires schema 101"
    )
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.MOVE_QUEUE_ITEM,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
                MusicAssistantServiceArgument.SHIFT: -1,
                MusicAssistantServiceArgument.USERNAME: "john",
            },
            blocking=True,
        )
    assert err.value.translation_key == "server_too_old"


async def test_media_player_move_queue_item_action_no_active_queue(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test move_queue_item raises a translated error when the player has no active queue."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.player_queues._queues.pop("test_group_player_1")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.MOVE_QUEUE_ITEM,
            {
                TargetKey.ENTITY_ID: "media_player.test_group_player_1",
                MusicAssistantServiceArgument.QUEUE_ITEM_ID: "queue_item_1",
                MusicAssistantServiceArgument.SHIFT: -1,
            },
            blocking=True,
        )
    assert err.value.translation_key == "no_active_queue"
