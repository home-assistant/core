"""The tests for the media_player platform."""

import math
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockEntityPlatform, async_mock_service

from homeassistant.components.media_player import (
    DOMAIN,
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerService,
    MediaType,
    SearchMedia,
    intent as media_player_intent,
)
from homeassistant.components.media_player.const import (
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import (
    STATE_IDLE,
    STATE_PAUSED,
    STATE_PLAYING,
    EntityStateAttribute,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    floor_registry as fr,
    intent,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.setup import async_setup_component


async def test_pause_media_player_intent(hass: HomeAssistant) -> None:
    """Test HassMediaPause intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PAUSE
    }

    hass.states.async_set(entity_id, STATE_PLAYING, attributes=attributes)
    calls = async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.MEDIA_PAUSE,
    )

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        {"name": {"value": "test media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.MEDIA_PAUSE
    assert call.data == {"entity_id": entity_id}

    # Test if not playing
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_PAUSE,
            {"name": {"value": "test media player"}},
        )

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature(0)
        },
    )

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_PAUSE,
            {"name": {"value": "test media player"}},
        )


async def test_unpause_media_player_intent(hass: HomeAssistant) -> None:
    """Test HassMediaUnpause intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    hass.states.async_set(entity_id, STATE_PAUSED)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        {"name": {"value": "test media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.MEDIA_PLAY
    assert call.data == {"entity_id": entity_id}


async def test_next_media_player_intent(hass: HomeAssistant) -> None:
    """Test HassMediaNext intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.NEXT_TRACK
    }

    hass.states.async_set(entity_id, STATE_PLAYING, attributes=attributes)

    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_NEXT_TRACK)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_NEXT,
        {"name": {"value": "test media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.MEDIA_NEXT_TRACK
    assert call.data == {"entity_id": entity_id}

    # Test if not playing
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_NEXT,
            {"name": {"value": "test media player"}},
        )

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature(0)
        },
    )

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_NEXT,
            {"name": {"value": "test media player"}},
        )


async def test_previous_media_player_intent(hass: HomeAssistant) -> None:
    """Test HassMediaPrevious intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PREVIOUS_TRACK
    }

    hass.states.async_set(entity_id, STATE_PLAYING, attributes=attributes)

    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PREVIOUS_TRACK)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PREVIOUS,
        {"name": {"value": "test media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.MEDIA_PREVIOUS_TRACK
    assert call.data == {"entity_id": entity_id}

    # Test if not playing
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_PREVIOUS,
            {"name": {"value": "test media player"}},
        )

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature(0)
        },
    )

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_PREVIOUS,
            {"name": {"value": "test media player"}},
        )


async def test_volume_media_player_intent(hass: HomeAssistant) -> None:
    """Test HassSetVolume intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_SET
    }

    hass.states.async_set(entity_id, STATE_PLAYING, attributes=attributes)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.VOLUME_SET)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME,
        {"name": {"value": "test media player"}, "volume_level": {"value": 50}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.VOLUME_SET
    assert call.data == {"entity_id": entity_id, "volume_level": 0.5}

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature(0)
        },
    )

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_SET_VOLUME,
            {"name": {"value": "test media player"}, "volume_level": {"value": 50}},
        )


async def test_media_player_mute_intent(hass: HomeAssistant) -> None:
    """Test HassMediaPlayerMute intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_MUTE
    }

    hass.states.async_set(entity_id, STATE_PLAYING, attributes=attributes)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.VOLUME_MUTE)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_PLAYER_MUTE,
        {"name": {"value": "test media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.VOLUME_MUTE
    assert call.data == {"entity_id": entity_id, "is_volume_muted": True}

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature(0)
        },
    )

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_PLAYER_MUTE,
            {"name": {"value": "test media player"}},
        )


async def test_media_player_unmute_intent(hass: HomeAssistant) -> None:
    """Test HassMediaPlayerMute intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_MUTE
    }

    hass.states.async_set(entity_id, STATE_PLAYING, attributes=attributes)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.VOLUME_MUTE)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_PLAYER_UNMUTE,
        {"name": {"value": "test media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == MediaPlayerService.VOLUME_MUTE
    assert call.data == {"entity_id": entity_id, "is_volume_muted": False}

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature(0)
        },
    )

    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_PLAYER_UNMUTE,
            {"name": {"value": "test media player"}},
        )


@pytest.mark.parametrize(
    ("intent_type", "slots"),
    [
        (media_player_intent.INTENT_MEDIA_PAUSE, {}),
        (media_player_intent.INTENT_MEDIA_UNPAUSE, {}),
        (media_player_intent.INTENT_MEDIA_NEXT, {}),
        (media_player_intent.INTENT_MEDIA_PREVIOUS, {}),
        (media_player_intent.INTENT_SET_VOLUME, {"volume_level": {"value": 50}}),
        (
            media_player_intent.INTENT_SET_VOLUME_RELATIVE,
            {"volume_step": {"value": "up"}},
        ),
        (media_player_intent.INTENT_PLAYER_MUTE, {}),
        (media_player_intent.INTENT_PLAYER_UNMUTE, {}),
    ],
)
@pytest.mark.parametrize(
    "context_slots", [{}, {"preferred_area_id": {"value": "kitchen"}}]
)
async def test_intent_requires_target(
    hass: HomeAssistant,
    intent_type: str,
    slots: dict[str, dict[str, str | int]],
    context_slots: dict[str, dict[str, str]],
) -> None:
    """Test that a call without a target does not control all media players."""
    assert await async_setup_component(hass, DOMAIN, {})
    await media_player_intent.async_setup_intents(hass)

    hass.states.async_set(
        f"{DOMAIN}.test_media_player",
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.NEXT_TRACK
            | MediaPlayerEntityFeature.PREVIOUS_TRACK
            | MediaPlayerEntityFeature.VOLUME_SET
            | MediaPlayerEntityFeature.VOLUME_MUTE
        },
    )
    calls = [
        async_mock_service(hass, DOMAIN, service)
        for service in (
            MediaPlayerService.MEDIA_PAUSE,
            MediaPlayerService.MEDIA_PLAY,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            MediaPlayerService.VOLUME_SET,
            MediaPlayerService.VOLUME_MUTE,
        )
    ]

    with pytest.raises(intent.IntentHandleError, match="Cannot target all devices"):
        await intent.async_handle(hass, "test", intent_type, slots | context_slots)
    await hass.async_block_till_done()

    assert not any(calls)


async def test_multiple_media_players(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test HassMedia* intents with multiple media players."""
    await media_player_intent.async_setup_intents(hass)

    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.VOLUME_SET
    }

    # House layout
    # Floor 1 (ground):
    #   - Kitchen
    #     - Smart speaker
    #   - Living room
    #     - TV
    #     - Smart speaker
    # Floor 2 (upstairs):
    #   - Bedroom
    #     - TV
    #     - Smart speaker
    #   - Bathroom
    #     - Smart speaker

    # Floor 1
    floor_1 = floor_registry.async_create("first floor", aliases={"ground"})
    area_kitchen = area_registry.async_get_or_create("kitchen")
    area_kitchen = area_registry.async_update(
        area_kitchen.id, floor_id=floor_1.floor_id
    )
    area_living_room = area_registry.async_get_or_create("living room")
    area_living_room = area_registry.async_update(
        area_living_room.id, floor_id=floor_1.floor_id
    )

    kitchen_smart_speaker = entity_registry.async_get_or_create(
        "media_player", "test", "kitchen_smart_speaker"
    )
    kitchen_smart_speaker = entity_registry.async_update_entity(
        kitchen_smart_speaker.entity_id, name="smart speaker", area_id=area_kitchen.id
    )
    hass.states.async_set(
        kitchen_smart_speaker.entity_id, STATE_PAUSED, attributes=attributes
    )

    living_room_smart_speaker = entity_registry.async_get_or_create(
        "media_player", "test", "living_room_smart_speaker"
    )
    living_room_smart_speaker = entity_registry.async_update_entity(
        living_room_smart_speaker.entity_id,
        name="smart speaker",
        area_id=area_living_room.id,
    )
    hass.states.async_set(
        living_room_smart_speaker.entity_id, STATE_PAUSED, attributes=attributes
    )

    living_room_tv = entity_registry.async_get_or_create(
        "media_player", "test", "living_room_tv"
    )
    living_room_tv = entity_registry.async_update_entity(
        living_room_tv.entity_id, name="TV", area_id=area_living_room.id
    )
    hass.states.async_set(
        living_room_tv.entity_id, STATE_PLAYING, attributes=attributes
    )

    # Floor 2
    floor_2 = floor_registry.async_create("second floor", aliases={"upstairs"})
    area_bedroom = area_registry.async_get_or_create("bedroom")
    area_bedroom = area_registry.async_update(
        area_bedroom.id, floor_id=floor_2.floor_id
    )
    area_bathroom = area_registry.async_get_or_create("bathroom")
    area_bathroom = area_registry.async_update(
        area_bathroom.id, floor_id=floor_2.floor_id
    )

    bedroom_tv = entity_registry.async_get_or_create(
        "media_player", "test", "bedroom_tv"
    )
    bedroom_tv = entity_registry.async_update_entity(
        bedroom_tv.entity_id, name="TV", area_id=area_bedroom.id
    )
    hass.states.async_set(bedroom_tv.entity_id, STATE_PLAYING, attributes=attributes)

    bedroom_smart_speaker = entity_registry.async_get_or_create(
        "media_player", "test", "bedroom_smart_speaker"
    )
    bedroom_smart_speaker = entity_registry.async_update_entity(
        bedroom_smart_speaker.entity_id, name="smart speaker", area_id=area_bedroom.id
    )
    hass.states.async_set(
        bedroom_smart_speaker.entity_id, STATE_PAUSED, attributes=attributes
    )

    bathroom_smart_speaker = entity_registry.async_get_or_create(
        "media_player", "test", "bathroom_smart_speaker"
    )
    bathroom_smart_speaker = entity_registry.async_update_entity(
        bathroom_smart_speaker.entity_id, name="smart speaker", area_id=area_bathroom.id
    )
    hass.states.async_set(
        bathroom_smart_speaker.entity_id, STATE_PAUSED, attributes=attributes
    )

    # -----

    # There are multiple TV's currently playing
    with pytest.raises(intent.MatchFailedError):
        response = await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_PAUSE,
            {"name": {"value": "TV"}},
        )

    # Pause the upstairs TV
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PAUSE)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        {"name": {"value": "TV"}, "floor": {"value": "upstairs"}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": bedroom_tv.entity_id}
    hass.states.async_set(bedroom_tv.entity_id, STATE_PAUSED, attributes=attributes)

    # Now we can pause the only playing TV (living room)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PAUSE)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        {"name": {"value": "TV"}},
    )

    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": living_room_tv.entity_id}
    hass.states.async_set(living_room_tv.entity_id, STATE_PAUSED, attributes=attributes)

    # Unpause the kitchen smart speaker (explicit area)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        {"name": {"value": "smart speaker"}, "area": {"value": "kitchen"}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": kitchen_smart_speaker.entity_id}
    hass.states.async_set(
        kitchen_smart_speaker.entity_id, STATE_PLAYING, attributes=attributes
    )

    # Unpause living room smart speaker (context area)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        {
            "name": {"value": "smart speaker"},
            "preferred_area_id": {"value": area_living_room.id},
        },
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": living_room_smart_speaker.entity_id}
    hass.states.async_set(
        living_room_smart_speaker.entity_id, STATE_PLAYING, attributes=attributes
    )

    # Unpause all of the upstairs media players
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        {"floor": {"value": "upstairs"}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 3
    assert {call.data["entity_id"] for call in calls} == {
        bedroom_tv.entity_id,
        bedroom_smart_speaker.entity_id,
        bathroom_smart_speaker.entity_id,
    }
    for entity in (bedroom_tv, bedroom_smart_speaker, bathroom_smart_speaker):
        hass.states.async_set(entity.entity_id, STATE_PLAYING, attributes=attributes)

    # Pause bedroom TV (context floor)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PAUSE)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        {
            "name": {"value": "TV"},
            "preferred_floor_id": {"value": floor_2.floor_id},
        },
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": bedroom_tv.entity_id}
    hass.states.async_set(bedroom_tv.entity_id, STATE_PAUSED, attributes=attributes)

    # Set volume in the bathroom
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.VOLUME_SET)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME,
        {"area": {"value": "bathroom"}, "volume_level": {"value": 50}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {
        "entity_id": bathroom_smart_speaker.entity_id,
        "volume_level": 0.5,
    }

    # Next track in the kitchen (only media player that is playing on ground floor)
    hass.states.async_set(
        living_room_smart_speaker.entity_id, STATE_PAUSED, attributes=attributes
    )

    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_NEXT_TRACK)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_NEXT,
        {"floor": {"value": "ground"}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": kitchen_smart_speaker.entity_id}

    # Pause the kitchen smart speaker (all ground floor media players are now paused)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PAUSE)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        {"area": {"value": "kitchen"}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": kitchen_smart_speaker.entity_id}

    hass.states.async_set(
        kitchen_smart_speaker.entity_id, STATE_PAUSED, attributes=attributes
    )

    # Unpause on the ground floor (only kitchen should be resumed)
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        {"floor": {"value": "ground"}},
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": kitchen_smart_speaker.entity_id}

    hass.states.async_set(
        kitchen_smart_speaker.entity_id, STATE_PLAYING, attributes=attributes
    )


async def test_manual_pause_unpause(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test unpausing a media player that was manually paused outside of voice."""
    await media_player_intent.async_setup_intents(hass)

    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PAUSE
    }

    # Create two playing devices in the same area
    area = area_registry.async_get_or_create("living room")
    area_slots = {"area": {"value": area.name}}

    device_1 = entity_registry.async_get_or_create("media_player", "test", "device-1")
    device_1 = entity_registry.async_update_entity(
        device_1.entity_id, name="device 1", area_id=area.id
    )
    hass.states.async_set(device_1.entity_id, STATE_PLAYING, attributes=attributes)

    device_2 = entity_registry.async_get_or_create("media_player", "test", "device-2")
    device_2 = entity_registry.async_update_entity(
        device_2.entity_id, name="device 2", area_id=area.id
    )
    hass.states.async_set(device_2.entity_id, STATE_PLAYING, attributes=attributes)

    # Pause both devices by voice
    context = Context()
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PAUSE)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        area_slots,
        context=context,
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 2

    hass.states.async_set(
        device_1.entity_id, STATE_PAUSED, attributes=attributes, context=context
    )
    hass.states.async_set(
        device_2.entity_id, STATE_PAUSED, attributes=attributes, context=context
    )

    # Unpause both devices by voice
    context = Context()
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        area_slots,
        context=context,
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 2

    hass.states.async_set(
        device_1.entity_id, STATE_PLAYING, attributes=attributes, context=context
    )
    hass.states.async_set(
        device_2.entity_id, STATE_PLAYING, attributes=attributes, context=context
    )

    # Pause the first device by voice
    context = Context()
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PAUSE)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_PAUSE,
        {"name": {"value": "device 1"}},
        context=context,
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": device_1.entity_id}

    hass.states.async_set(
        device_1.entity_id, STATE_PAUSED, attributes=attributes, context=context
    )

    # "Manually" pause the second device (outside of voice)
    context = Context()
    hass.states.async_set(
        device_2.entity_id, STATE_PAUSED, attributes=attributes, context=context
    )

    # Unpause without a name.
    # Should resume the more recently (manually) paused device.
    context = Context()
    calls = async_mock_service(hass, DOMAIN, MediaPlayerService.MEDIA_PLAY)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_UNPAUSE,
        area_slots,
        context=context,
    )
    await hass.async_block_till_done()
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": device_2.entity_id}


async def test_search_and_play_media_player_intent(hass: HomeAssistant) -> None:
    """Test HassMediaSearchAndPlay intent for media players."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.SEARCH_MEDIA
        | MediaPlayerEntityFeature.PLAY_MEDIA
    }
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)

    # Test successful search and play
    search_result_item = BrowseMedia(
        title="Test Track",
        media_class=MediaClass.MUSIC,
        media_content_type=MediaType.MUSIC,
        media_content_id="library/artist/123/album/456/track/789",
        can_play=True,
        can_expand=False,
    )

    # Mock service calls
    search_results = [search_result_item]
    search_calls = async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.SEARCH_MEDIA,
        response={entity_id: SearchMedia(result=search_results)},
    )
    play_calls = async_mock_service(hass, DOMAIN, MediaPlayerService.PLAY_MEDIA)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
        {"search_query": {"value": "test query"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE

    # Response should contain a "media" slot with the matched item.
    assert not response.speech
    media = response.speech_slots.get("media")
    assert media["title"] == "Test Track"

    assert len(search_calls) == 1
    search_call = search_calls[0]
    assert search_call.domain == DOMAIN
    assert search_call.service == MediaPlayerService.SEARCH_MEDIA
    assert search_call.data == {
        "entity_id": entity_id,
        "search_query": "test query",
    }

    assert len(play_calls) == 1
    play_call = play_calls[0]
    assert play_call.domain == DOMAIN
    assert play_call.service == MediaPlayerService.PLAY_MEDIA
    assert play_call.data == {
        "entity_id": entity_id,
        "media_content_id": search_result_item.media_content_id,
        "media_content_type": search_result_item.media_content_type,
    }

    # Test no search results
    search_results.clear()
    with pytest.raises(intent.IntentHandleError, match="No results found") as err:
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {"search_query": {"value": "another query"}},
        )
    await hass.async_block_till_done()

    assert err.value.response_key == "media_not_found"
    assert len(search_calls) == 2  # Search was called again
    assert len(play_calls) == 1  # Play was not called again

    # Test feature not supported
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        attributes={},
    )
    with pytest.raises(intent.MatchFailedError):
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {"search_query": {"value": "test query"}},
        )

    # Test feature not supported (missing SEARCH_MEDIA)
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY_MEDIA
        },
    )
    with pytest.raises(intent.MatchFailedError):
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {"search_query": {"value": "test query"}},
        )

    # Test play media service errors
    search_results.append(search_result_item)
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)

    async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        raise_exception=HomeAssistantError("Play failed"),
    )
    with pytest.raises(intent.IntentHandleError, match="Error playing media") as err:
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {"search_query": {"value": "play error query"}},
        )

    assert err.value.response_key is None

    # Test search service error
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)
    async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.SEARCH_MEDIA,
        raise_exception=HomeAssistantError("Search failed"),
    )
    with pytest.raises(intent.IntentHandleError, match="Error searching media") as err:
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {"search_query": {"value": "error query"}},
        )
    assert err.value.response_key is None


@pytest.mark.parametrize(
    ("media_class", "response_key"),
    [
        (MediaClass.ARTIST, "media_artist_not_found"),
        (MediaClass.TRACK, "media_track_not_found"),
        (MediaClass.ALBUM, "media_album_not_found"),
        (MediaClass.PLAYLIST, "media_not_found"),
    ],
)
async def test_search_and_play_media_player_intent_no_results(
    hass: HomeAssistant, media_class: MediaClass, response_key: str
) -> None:
    """Test localized error keys for valid searches without matches."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: (
                MediaPlayerEntityFeature.SEARCH_MEDIA
                | MediaPlayerEntityFeature.PLAY_MEDIA
            )
        },
    )
    search_calls = async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.SEARCH_MEDIA,
        response={entity_id: SearchMedia(result=[])},
    )
    play_calls = async_mock_service(hass, DOMAIN, MediaPlayerService.PLAY_MEDIA)

    with pytest.raises(intent.IntentHandleError, match="No results found") as err:
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {
                "search_query": {"value": "unknown media"},
                "media_class": {"value": media_class.value},
            },
        )

    assert err.value.response_key == response_key
    assert len(search_calls) == 1
    assert not play_calls


async def test_search_and_play_media_player_intent_missing_response(
    hass: HomeAssistant,
) -> None:
    """Test that missing player responses remain technical errors."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: (
                MediaPlayerEntityFeature.SEARCH_MEDIA
                | MediaPlayerEntityFeature.PLAY_MEDIA
            )
        },
    )
    async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.SEARCH_MEDIA,
        response={f"{DOMAIN}.other_player": SearchMedia(result=[])},
    )
    play_calls = async_mock_service(hass, DOMAIN, MediaPlayerService.PLAY_MEDIA)

    with pytest.raises(
        intent.IntentHandleError, match="Missing media search response"
    ) as err:
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {"search_query": {"value": "unknown media"}},
        )

    assert err.value.response_key is None
    assert not play_calls


async def test_search_and_play_media_player_intent_with_media_class(
    hass: HomeAssistant,
) -> None:
    """Test HassMediaSearchAndPlay intent with media_class parameter."""
    await media_player_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_media_player"
    attributes = {
        EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.SEARCH_MEDIA
        | MediaPlayerEntityFeature.PLAY_MEDIA
    }
    hass.states.async_set(entity_id, STATE_IDLE, attributes=attributes)

    # Test successful search and play with media_class filter
    search_result_item = BrowseMedia(
        title="Test Album",
        media_class=MediaClass.ALBUM,
        media_content_type=MediaType.ALBUM,
        media_content_id="library/album/123",
        can_play=True,
        can_expand=False,
    )

    # Mock service calls
    search_results = [search_result_item]
    search_calls = async_mock_service(
        hass,
        DOMAIN,
        MediaPlayerService.SEARCH_MEDIA,
        response={entity_id: SearchMedia(result=search_results)},
    )
    play_calls = async_mock_service(hass, DOMAIN, MediaPlayerService.PLAY_MEDIA)

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
        {"search_query": {"value": "test album"}, "media_class": {"value": "album"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE

    # Response should contain a "media" slot with the matched item.
    assert not response.speech
    media = response.speech_slots.get("media")
    assert media["title"] == "Test Album"

    assert len(search_calls) == 1
    search_call = search_calls[0]
    assert search_call.domain == DOMAIN
    assert search_call.service == MediaPlayerService.SEARCH_MEDIA
    assert search_call.data == {
        "entity_id": entity_id,
        "search_query": "test album",
        "media_filter_classes": ["album"],
    }

    assert len(play_calls) == 1
    play_call = play_calls[0]
    assert play_call.domain == DOMAIN
    assert play_call.service == MediaPlayerService.PLAY_MEDIA
    assert play_call.data == {
        "entity_id": entity_id,
        "media_content_id": search_result_item.media_content_id,
        "media_content_type": search_result_item.media_content_type,
    }

    # Test with invalid media_class (should raise validation error)
    with pytest.raises(intent.InvalidSlotInfo):
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_MEDIA_SEARCH_AND_PLAY,
            {
                "search_query": {"value": "test query"},
                "media_class": {"value": "invalid_class"},
            },
        )


@pytest.mark.parametrize(
    ("direction", "volume_change", "volume_change_int"),
    [("up", 0.1, 20), ("down", -0.1, -20)],
)
async def test_volume_relative_media_player_intent(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    direction: str,
    volume_change: float,
    volume_change_int: int,
) -> None:
    """Test relative volume intents for media players."""
    assert await async_setup_component(hass, DOMAIN, {})
    await media_player_intent.async_setup_intents(hass)

    component: EntityComponent[MediaPlayerEntity] = hass.data[DOMAIN]
    area = area_registry.async_get_or_create("kitchen")

    default_volume = 0.5

    class VolumeTestMediaPlayer(MediaPlayerEntity):
        _attr_supported_features = MediaPlayerEntityFeature.VOLUME_SET
        _attr_volume_level = default_volume
        _attr_volume_step = 0.1
        _attr_state = MediaPlayerState.IDLE

        async def async_set_volume_level(self, volume):
            self._attr_volume_level = volume

    idle_entity = VolumeTestMediaPlayer()
    idle_entity.hass = hass
    idle_entity.platform = MockEntityPlatform(hass)
    idle_entity.entity_id = f"{DOMAIN}.idle_media_player"
    idle_entity._attr_unique_id = "idle"
    await component.async_add_entities([idle_entity])
    entity_registry.async_update_entity(
        idle_entity.entity_id, name="Idle Media Player", area_id=area.id
    )

    hass.states.async_set(
        idle_entity.entity_id,
        STATE_IDLE,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_SET,
            EntityStateAttribute.FRIENDLY_NAME: "Idle Media Player",
        },
    )

    idle_expected_volume = default_volume

    # Only 1 media player is in the area, so it's targeted even though its idle
    assert idle_entity.volume_level is not None
    assert math.isclose(idle_entity.volume_level, idle_expected_volume)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME_RELATIVE,
        {"volume_step": {"value": direction}, "area": {"value": "kitchen"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(response.success_results) == 1
    assert response.success_results[0].type is intent.IntentResponseTargetType.ENTITY
    assert response.success_results[0].name == "Idle Media Player"
    assert response.success_results[0].id == idle_entity.entity_id
    idle_expected_volume += volume_change
    assert math.isclose(idle_entity.volume_level, idle_expected_volume)

    # Multiple media players (playing one should be targeted)
    playing_entity = VolumeTestMediaPlayer()
    playing_entity.hass = hass
    playing_entity.platform = MockEntityPlatform(hass)
    playing_entity.entity_id = f"{DOMAIN}.playing_media_player"
    playing_entity._attr_unique_id = "playing"
    await component.async_add_entities([playing_entity])
    entity_registry.async_update_entity(
        playing_entity.entity_id, name="Playing Media Player", area_id=area.id
    )

    hass.states.async_set(
        playing_entity.entity_id,
        STATE_PLAYING,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_SET,
            EntityStateAttribute.FRIENDLY_NAME: "Playing Media Player",
        },
    )

    playing_expected_volume = default_volume
    assert playing_entity.volume_level is not None
    assert math.isclose(playing_entity.volume_level, playing_expected_volume)
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME_RELATIVE,
        {"volume_step": {"value": direction}, "area": {"value": "kitchen"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(response.success_results) == 1
    assert response.success_results[0].type is intent.IntentResponseTargetType.ENTITY
    assert response.success_results[0].name == "Playing Media Player"
    assert response.success_results[0].id == playing_entity.entity_id
    playing_expected_volume += volume_change
    assert math.isclose(idle_entity.volume_level, idle_expected_volume)
    assert math.isclose(playing_entity.volume_level, playing_expected_volume)

    # We can still target by name even if the media player is idle
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME_RELATIVE,
        {"volume_step": {"value": direction}, "name": {"value": "Idle media player"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    idle_expected_volume += volume_change
    assert math.isclose(idle_entity.volume_level, idle_expected_volume)
    assert math.isclose(playing_entity.volume_level, playing_expected_volume)
    assert len(response.success_results) == 1
    assert response.success_results[0].type is intent.IntentResponseTargetType.ENTITY
    assert response.success_results[0].name == "Idle Media Player"
    assert response.success_results[0].id == idle_entity.entity_id

    # Set relative volume by percent
    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME_RELATIVE,
        {"volume_step": {"value": volume_change_int}, "area": {"value": "kitchen"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    playing_expected_volume += volume_change_int / 100
    assert math.isclose(idle_entity.volume_level, idle_expected_volume)
    assert math.isclose(playing_entity.volume_level, playing_expected_volume)
    assert len(response.success_results) == 1
    assert response.success_results[0].type is intent.IntentResponseTargetType.ENTITY
    assert response.success_results[0].name == "Playing Media Player"
    assert response.success_results[0].id == playing_entity.entity_id

    # Test error in method
    with (
        patch.object(
            playing_entity, "async_volume_up", side_effect=RuntimeError("boom!")
        ),
        pytest.raises(intent.IntentError),
    ):
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_SET_VOLUME_RELATIVE,
            {"volume_step": {"value": "up"}, "area": {"value": "kitchen"}},
        )

    # Multiple idle media players should not match
    hass.states.async_set(
        playing_entity.entity_id,
        STATE_IDLE,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_SET
        },
    )

    with pytest.raises(intent.MatchFailedError):
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_SET_VOLUME_RELATIVE,
            {"volume_step": {"value": direction}, "area": {"value": "kitchen"}},
        )

    # Test feature not supported
    for entity in (idle_entity, playing_entity):
        entity._attr_supported_features = MediaPlayerEntityFeature(0)
        entity._attr_state = MediaPlayerState.PLAYING
        entity.async_write_ha_state()

    with pytest.raises(intent.MatchFailedError):
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_SET_VOLUME_RELATIVE,
            {"volume_step": {"value": direction}, "area": {"value": "kitchen"}},
        )


@pytest.mark.parametrize("direction", ["up", "down"])
async def test_volume_relative_step_only_player(
    hass: HomeAssistant, direction: str
) -> None:
    """Test a player with volume buttons and no volume level."""
    assert await async_setup_component(hass, DOMAIN, {})
    await media_player_intent.async_setup_intents(hass)

    class StepMediaPlayer(MediaPlayerEntity):
        _attr_name = "Amplifier"
        _attr_state = MediaPlayerState.ON
        _attr_supported_features = MediaPlayerEntityFeature.VOLUME_STEP

    player = StepMediaPlayer()
    component: EntityComponent[MediaPlayerEntity] = hass.data[DOMAIN]
    await component.async_add_entities([player])

    slots = {"name": {"value": "Amplifier"}, "volume_step": {"value": direction}}
    with patch.object(player, f"async_volume_{direction}") as volume_button:
        response = await intent.async_handle(
            hass, "test", media_player_intent.INTENT_SET_VOLUME_RELATIVE, slots
        )
    volume_button.assert_awaited_once_with()
    assert [target.id for target in response.success_results] == [player.entity_id]

    with pytest.raises(intent.MatchFailedError) as err:
        await intent.async_handle(
            hass,
            "test",
            media_player_intent.INTENT_SET_VOLUME_RELATIVE,
            {**slots, "volume_step": {"value": 10}},
        )
    assert err.value.result.no_match_reason is intent.MatchFailedReason.FEATURE


async def test_volume_relative_multiple_media_players_report_all_success(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test relative volume reports every successfully targeted media player."""
    assert await async_setup_component(hass, DOMAIN, {})
    await media_player_intent.async_setup_intents(hass)

    component: EntityComponent[MediaPlayerEntity] = hass.data[DOMAIN]
    area = area_registry.async_get_or_create("kitchen")

    class VolumeTestMediaPlayer(MediaPlayerEntity):
        _attr_supported_features = MediaPlayerEntityFeature.VOLUME_SET
        _attr_volume_level = 0.5
        _attr_volume_step = 0.1
        _attr_state = MediaPlayerState.PLAYING

        async def async_set_volume_level(self, volume):
            self._attr_volume_level = volume

    entities = []
    for index in range(2):
        entity = VolumeTestMediaPlayer()
        entity.hass = hass
        entity.platform = MockEntityPlatform(hass)
        entity.entity_id = f"{DOMAIN}.playing_media_player_{index}"
        entity._attr_unique_id = f"playing_{index}"
        entities.append(entity)

    await component.async_add_entities(entities)

    for index, entity in enumerate(entities):
        entity_registry.async_update_entity(entity.entity_id, area_id=area.id)
        hass.states.async_set(
            entity.entity_id,
            STATE_PLAYING,
            attributes={
                EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.VOLUME_SET,
                EntityStateAttribute.FRIENDLY_NAME: f"Playing Media Player {index}",
            },
        )

    response = await intent.async_handle(
        hass,
        "test",
        media_player_intent.INTENT_SET_VOLUME_RELATIVE,
        {"volume_step": {"value": "up"}, "area": {"value": "kitchen"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(response.success_results) == 2
    assert all(
        result.type is intent.IntentResponseTargetType.ENTITY
        for result in response.success_results
    )
    assert {result.id for result in response.success_results} == {
        entity.entity_id for entity in entities
    }
