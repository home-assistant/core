"""The tests for the Media group platform."""

import asyncio
from unittest.mock import MagicMock, Mock, patch

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.group import DOMAIN
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_DOMAIN,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_BUFFERING,
    STATE_IDLE,
    STATE_OFF,
    STATE_ON,
    STATE_PAUSED,
    STATE_PLAYING,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform, entity_registry as er
from homeassistant.setup import async_setup_component


@pytest.fixture(name="mock_media_seek")
def media_player_media_seek_fixture():
    """Mock demo YouTube player media seek."""
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_seek",
        autospec=True,
    ) as seek:
        yield seek


async def test_default_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test media group default state."""
    hass.states.async_set("media_player.player_1", "on")
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
                "name": "Media group",
                "unique_id": "unique_identifier",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("media_player.media_group")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes.get(ATTR_ENTITY_ID) == [
        "media_player.player_1",
        "media_player.player_2",
    ]

    entry = entity_registry.async_get("media_player.media_group")
    assert entry
    assert entry.unique_id == "unique_identifier"


async def test_state_reporting(hass: HomeAssistant) -> None:
    """Test the state reporting.

    The group state is unavailable if all group members are unavailable.
    Otherwise, the group state is unknown if all group members are unknown.
    Otherwise, the group state is buffering if all group members are buffering.
    Otherwise, the group state is idle if all group members are idle.
    Otherwise, the group state is paused if all group members are paused.
    Otherwise, the group state is playing if all group members are playing.
    Otherwise, the group state is on if at least one group member is
    not off, unavailable or unknown.
    Otherwise, the group state is off.
    """
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # Initial state with no group member in the state machine -> unavailable
    assert hass.states.get("media_player.media_group").state == STATE_UNAVAILABLE

    # All group members unavailable -> unavailable
    hass.states.async_set("media_player.player_1", STATE_UNAVAILABLE)
    hass.states.async_set("media_player.player_2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.media_group").state == STATE_UNAVAILABLE

    # The group state is unknown if all group members are unknown or unavailable.
    for state_1 in (
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        hass.states.async_set("media_player.player_1", state_1)
        hass.states.async_set("media_player.player_2", STATE_UNKNOWN)
        await hass.async_block_till_done()
        assert hass.states.get("media_player.media_group").state == STATE_UNKNOWN

    # All group members buffering -> buffering
    # All group members idle -> idle
    # All group members paused -> paused
    # All group members playing -> playing
    # All group members unavailable -> unavailable
    # All group members unknown -> unknown
    for state in (
        STATE_BUFFERING,
        STATE_IDLE,
        STATE_PAUSED,
        STATE_PLAYING,
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        hass.states.async_set("media_player.player_1", state)
        hass.states.async_set("media_player.player_2", state)
        await hass.async_block_till_done()
        assert hass.states.get("media_player.media_group").state == state

    # At least one member not off, unavailable or unknown -> on
    for state_1 in (STATE_BUFFERING, STATE_IDLE, STATE_ON, STATE_PAUSED, STATE_PLAYING):
        for state_2 in (STATE_OFF, STATE_UNAVAILABLE, STATE_UNKNOWN):
            hass.states.async_set("media_player.player_1", state_1)
            hass.states.async_set("media_player.player_2", state_2)
            await hass.async_block_till_done()
            assert hass.states.get("media_player.media_group").state == STATE_ON

    # Otherwise off
    for state_1 in (STATE_OFF, STATE_UNAVAILABLE, STATE_UNKNOWN):
        hass.states.async_set("media_player.player_1", state_1)
        hass.states.async_set("media_player.player_2", STATE_OFF)
        await hass.async_block_till_done()
        assert hass.states.get("media_player.media_group").state == STATE_OFF

    # All group members in same invalid state -> unknown
    hass.states.async_set("media_player.player_1", "invalid_state")
    hass.states.async_set("media_player.player_2", "invalid_state")
    await hass.async_block_till_done()
    assert hass.states.get("media_player.media_group").state == STATE_UNKNOWN

    # All group members removed from the state machine -> unavailable
    hass.states.async_remove("media_player.player_1")
    hass.states.async_remove("media_player.player_2")
    await hass.async_block_till_done()
    assert hass.states.get("media_player.media_group").state == STATE_UNAVAILABLE


async def test_supported_features(hass: HomeAssistant) -> None:
    """Test supported features reporting."""
    pause_play_stop = (
        MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.STOP
    )
    play_media = (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
        | MediaPlayerEntityFeature.MEDIA_ENQUEUE
    )
    volume = (
        MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
    )

    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "media_player.player_1", STATE_ON, {EntityStateAttribute.SUPPORTED_FEATURES: 0}
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    hass.states.async_set(
        "media_player.player_1",
        STATE_ON,
        {EntityStateAttribute.SUPPORTED_FEATURES: pause_play_stop},
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == pause_play_stop

    hass.states.async_set(
        "media_player.player_2",
        STATE_OFF,
        {EntityStateAttribute.SUPPORTED_FEATURES: play_media | volume},
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == pause_play_stop | play_media | volume
    )

    hass.states.async_set(
        "media_player.player_2",
        STATE_OFF,
        {EntityStateAttribute.SUPPORTED_FEATURES: play_media},
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == pause_play_stop | play_media
    )


async def test_service_calls(hass: HomeAssistant, mock_media_seek: Mock) -> None:
    """Test service calls."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "media_player.bedroom",
                        "media_player.kitchen",
                        "media_player.living_room",
                    ],
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert hass.states.get("media_player.media_group").state == STATE_PLAYING
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )

    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_OFF
    assert hass.states.get("media_player.kitchen").state == STATE_OFF
    assert hass.states.get("media_player.living_room").state == STATE_OFF

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_PLAYING
    assert hass.states.get("media_player.kitchen").state == STATE_PLAYING
    assert hass.states.get("media_player.living_room").state == STATE_PLAYING

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_PAUSE,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_PAUSED
    assert hass.states.get("media_player.kitchen").state == STATE_PAUSED
    assert hass.states.get("media_player.living_room").state == STATE_PAUSED

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_PLAY,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_PLAYING
    assert hass.states.get("media_player.kitchen").state == STATE_PLAYING
    assert hass.states.get("media_player.living_room").state == STATE_PLAYING

    # ATTR_MEDIA_TRACK is not supported by bedroom and living_room players
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_TRACK
        ]
        == 1
    )
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_NEXT_TRACK,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_TRACK
        ]
        == 2
    )

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_PREVIOUS_TRACK,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_TRACK
        ]
        == 1
    )

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "some_type",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "some_id",
        },
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID
        ]
        == "some_id"
    )
    # media_player.kitchen is skipped because it always returns "bounzz-1"
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID
        ]
        == "some_id"
    )

    state = hass.states.get("media_player.media_group")
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.SEEK
    )
    assert not mock_media_seek.called

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.SEEK_POSITION: 100,
        },
    )
    await hass.async_block_till_done()
    assert mock_media_seek.called

    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 1
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 1
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 1
    )
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.6
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.6
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.6
    )

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )

    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is False
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is False
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is False
    )
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is True
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is True
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is True
    )

    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is False
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is False
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is False
    )
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.SHUFFLE_SET,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.SHUFFLE: True,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.bedroom").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is True
    )
    assert (
        hass.states.get("media_player.kitchen").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is True
    )
    assert (
        hass.states.get("media_player.living_room").attributes[
            MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE
        ]
        is True
    )

    assert hass.states.get("media_player.bedroom").state == STATE_PLAYING
    assert hass.states.get("media_player.kitchen").state == STATE_PLAYING
    assert hass.states.get("media_player.living_room").state == STATE_PLAYING
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.CLEAR_PLAYLIST,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    # SERVICE_CLEAR_PLAYLIST is not supported by bedroom and living_room players
    assert hass.states.get("media_player.kitchen").state == STATE_OFF

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_PLAY,
        {TargetKey.ENTITY_ID: "media_player.kitchen"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_PLAYING
    assert hass.states.get("media_player.kitchen").state == STATE_PLAYING
    assert hass.states.get("media_player.living_room").state == STATE_PLAYING
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.MEDIA_STOP,
        {TargetKey.ENTITY_ID: "media_player.media_group"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_OFF
    assert hass.states.get("media_player.kitchen").state == STATE_OFF
    assert hass.states.get("media_player.living_room").state == STATE_OFF


async def test_nested_group(hass: HomeAssistant) -> None:
    """Test nested media group."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": ["media_player.group_1"],
                    "name": "Nested Group",
                },
                {
                    "platform": DOMAIN,
                    "entities": ["media_player.bedroom", "media_player.kitchen"],
                    "name": "Group 1",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("media_player.group_1")
    assert state is not None
    assert state.state == STATE_PLAYING
    assert state.attributes.get(ATTR_ENTITY_ID) == [
        "media_player.bedroom",
        "media_player.kitchen",
    ]

    state = hass.states.get("media_player.nested_group")
    assert state is not None
    assert state.state == STATE_PLAYING
    assert state.attributes.get(ATTR_ENTITY_ID) == ["media_player.group_1"]

    # Test controlling the nested group
    async with asyncio.timeout(0.5):
        await hass.services.async_call(
            MEDIA_DOMAIN,
            MediaPlayerService.TURN_OFF,
            {TargetKey.ENTITY_ID: "media_player.group_1"},
            blocking=True,
        )

    await hass.async_block_till_done()
    assert hass.states.get("media_player.bedroom").state == STATE_OFF
    assert hass.states.get("media_player.kitchen").state == STATE_OFF
    assert hass.states.get("media_player.group_1").state == STATE_OFF
    assert hass.states.get("media_player.nested_group").state == STATE_OFF


async def test_service_play_media_kwargs(hass: HomeAssistant) -> None:
    """Test that kwargs get passed through on play_media service call."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "media_player.bedroom",
                        "media_player.living_room",
                    ],
                },
            ]
        },
    )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    platform = entity_platform.async_get_platforms(hass, "media_player")[0]
    mp_bedroom = platform.domain_entities["media_player.bedroom"]
    mp_bedroom.play_media = MagicMock()

    mp_living_room = platform.domain_entities["media_player.living_room"]
    mp_living_room.play_media = MagicMock()

    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "some_type",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "some_id",
            MediaPlayerServiceArgument.ANNOUNCE: "true",
            MediaPlayerServiceArgument.EXTRA: {
                "volume": 20,
            },
        },
    )
    await hass.async_block_till_done()

    assert mp_bedroom.play_media.call_count == 1
    mp_bedroom.play_media.assert_called_with(
        "some_type", "some_id", announce=True, extra={"volume": 20}
    )

    assert mp_living_room.play_media.call_count == 1
    mp_living_room.play_media.assert_called_with(
        "some_type", "some_id", announce=True, extra={"volume": 20}
    )


async def test_state_listener_removed_with_entity(hass: HomeAssistant) -> None:
    """Test the member state listener is removed when the group is removed."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
            }
        },
    )
    await hass.async_block_till_done()

    entity = hass.data[MEDIA_DOMAIN].get_entity("media_player.media_group")
    await entity.async_remove()

    assert entity.state is None
    hass.states.async_set("media_player.player_1", STATE_ON)
    await hass.async_block_till_done()

    assert entity.state is None


async def test_first_available_state_reporting(hass: HomeAssistant) -> None:
    """Test the state reporting in first available mode.

    The group mirrors the first member in the configured order whose state is
    neither unavailable nor unknown. The group is unavailable only if all
    members are unavailable or missing.
    """
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
                "mode": "first_available",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # No member in the state machine -> unavailable
    state = hass.states.get("media_player.media_group")
    assert state.state == STATE_UNAVAILABLE

    # All members unavailable -> unavailable
    hass.states.async_set("media_player.player_1", STATE_UNAVAILABLE)
    hass.states.async_set("media_player.player_2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("media_player.media_group").state == STATE_UNAVAILABLE

    # Members unknown or unavailable -> unknown, no member selected
    hass.states.async_set("media_player.player_2", STATE_UNKNOWN)
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["first_available_entity_id"] is None

    # Only the second member available -> mirror the second member
    hass.states.async_set("media_player.player_2", STATE_PLAYING)
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.state == STATE_PLAYING
    assert state.attributes["first_available_entity_id"] == "media_player.player_2"

    # The first member becomes available -> mirror the first member, even if off
    hass.states.async_set("media_player.player_1", STATE_OFF)
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.state == STATE_OFF
    assert state.attributes["first_available_entity_id"] == "media_player.player_1"

    # The first member drops out again -> fall back to the second member
    hass.states.async_set("media_player.player_1", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.state == STATE_PLAYING
    assert state.attributes["first_available_entity_id"] == "media_player.player_2"


async def test_first_available_supported_features(hass: HomeAssistant) -> None:
    """Test supported features are taken from the first available member only."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
                "mode": "first_available",
            }
        },
    )
    await hass.async_block_till_done()

    play_media = MediaPlayerEntityFeature.PLAY_MEDIA
    announce = MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    hass.states.async_set(
        "media_player.player_1", STATE_IDLE, {ATTR_SUPPORTED_FEATURES: play_media}
    )
    hass.states.async_set(
        "media_player.player_2",
        STATE_IDLE,
        {ATTR_SUPPORTED_FEATURES: play_media | announce},
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == play_media

    hass.states.async_set(
        "media_player.player_1",
        STATE_UNAVAILABLE,
        {ATTR_SUPPORTED_FEATURES: play_media},
    )
    await hass.async_block_till_done()
    state = hass.states.get("media_player.media_group")
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == play_media | announce


async def test_first_available_service_calls(hass: HomeAssistant) -> None:
    """Test commands are only sent to the first available member."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "media_player.bedroom",
                        "media_player.living_room",
                    ],
                    "mode": "first_available",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    platform = entity_platform.async_get_platforms(hass, "media_player")[0]
    mp_bedroom = platform.domain_entities["media_player.bedroom"]
    mp_bedroom.play_media = MagicMock()
    mp_living_room = platform.domain_entities["media_player.living_room"]
    mp_living_room.play_media = MagicMock()

    play_media_data = {
        TargetKey.ENTITY_ID: "media_player.media_group",
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
        MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "some_id",
        MediaPlayerServiceArgument.ANNOUNCE: True,
    }

    await hass.services.async_call(
        MEDIA_DOMAIN, MediaPlayerService.PLAY_MEDIA, play_media_data, blocking=True
    )
    await hass.async_block_till_done()
    assert mp_bedroom.play_media.call_count == 1
    mp_bedroom.play_media.assert_called_with(
        "music", "some_id", announce=True, extra={}
    )
    assert mp_living_room.play_media.call_count == 0

    # The first member drops out -> commands go to the next member
    mp_bedroom._attr_available = False
    mp_bedroom.async_write_ha_state()
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.media_group").attributes[
            "first_available_entity_id"
        ]
        == "media_player.living_room"
    )

    await hass.services.async_call(
        MEDIA_DOMAIN, MediaPlayerService.PLAY_MEDIA, play_media_data, blocking=True
    )
    await hass.async_block_till_done()
    assert mp_bedroom.play_media.call_count == 1
    assert mp_living_room.play_media.call_count == 1

    # Volume is only set on the selected member
    await hass.services.async_call(
        MEDIA_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: "media_player.media_group",
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.3,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("media_player.living_room").attributes[ATTR_MEDIA_VOLUME_LEVEL]
        == 0.3
    )
    assert (
        hass.states.get("media_player.bedroom").attributes.get(ATTR_MEDIA_VOLUME_LEVEL)
        != 0.3
    )


async def test_first_available_partial_features(hass: HomeAssistant) -> None:
    """Test only the features of the selected member itself are offered."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
                "mode": "first_available",
            }
        },
    )
    await hass.async_block_till_done()

    hass.states.async_set(
        "media_player.player_1",
        STATE_IDLE,
        {
            ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.STOP
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_STEP
        },
    )
    hass.states.async_set(
        "media_player.player_2",
        STATE_IDLE,
        {ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY},
    )
    await hass.async_block_till_done()

    state = hass.states.get("media_player.media_group")
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == (
        MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.VOLUME_STEP
    )


async def test_first_available_volume_step(hass: HomeAssistant) -> None:
    """Test volume up and down are forwarded to the selected member."""
    await async_setup_component(
        hass,
        MEDIA_DOMAIN,
        {
            MEDIA_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["media_player.player_1", "media_player.player_2"],
                "mode": "first_available",
            }
        },
    )
    await hass.async_block_till_done()

    hass.states.async_set("media_player.player_1", STATE_UNAVAILABLE)
    hass.states.async_set(
        "media_player.player_2",
        STATE_IDLE,
        {ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_STEP},
    )
    await hass.async_block_till_done()

    volume_up_calls = async_mock_service(
        hass, MEDIA_DOMAIN, MediaPlayerService.VOLUME_UP
    )
    volume_down_calls = async_mock_service(
        hass, MEDIA_DOMAIN, MediaPlayerService.VOLUME_DOWN
    )
    group = hass.data[MEDIA_DOMAIN].get_entity("media_player.media_group")

    await group.async_volume_up()
    await group.async_volume_down()
    await hass.async_block_till_done()

    assert len(volume_up_calls) == 1
    assert volume_up_calls[0].data[ATTR_ENTITY_ID] == {"media_player.player_2"}
    assert len(volume_down_calls) == 1
    assert volume_down_calls[0].data[ATTR_ENTITY_ID] == {"media_player.player_2"}
