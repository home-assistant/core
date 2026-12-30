"""The tests for the lawn mower platform."""

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.lawn_mower import (
    DOMAIN,
    LawnMowerActivity,
    LawnMowerEntityFeature,
    LawnMowerService,
    intent as lawn_mower_intent,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er, intent


async def test_start_lawn_mower_intent(hass: HomeAssistant) -> None:
    """Test HassLawnMowerStartMowing intent for lawn mowers."""
    await lawn_mower_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_lawn_mower"
    hass.states.async_set(
        entity_id,
        LawnMowerActivity.DOCKED,
        {EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.START_MOWING},
    )
    calls = async_mock_service(hass, DOMAIN, LawnMowerService.START_MOWING)

    response = await intent.async_handle(
        hass,
        "test",
        lawn_mower_intent.INTENT_LANW_MOWER_START_MOWING,
        {"name": {"value": "test lawn mower"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == LawnMowerService.START_MOWING
    assert call.data == {"entity_id": entity_id}


async def test_start_lawn_mower_without_name(hass: HomeAssistant) -> None:
    """Test starting a lawn mower without specifying the name."""
    await lawn_mower_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_lawn_mower"
    hass.states.async_set(
        entity_id,
        LawnMowerActivity.DOCKED,
        {EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.START_MOWING},
    )
    calls = async_mock_service(hass, DOMAIN, LawnMowerService.START_MOWING)

    response = await intent.async_handle(
        hass, "test", lawn_mower_intent.INTENT_LANW_MOWER_START_MOWING, {}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == LawnMowerService.START_MOWING
    assert call.data == {"entity_id": entity_id}


async def test_stop_lawn_mower_intent(hass: HomeAssistant) -> None:
    """Test HassLawnMowerDock intent for lawn mowers."""
    await lawn_mower_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_lawn_mower"
    hass.states.async_set(
        entity_id,
        LawnMowerActivity.MOWING,
        {EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.DOCK},
    )
    calls = async_mock_service(hass, DOMAIN, LawnMowerService.DOCK)

    response = await intent.async_handle(
        hass,
        "test",
        lawn_mower_intent.INTENT_LANW_MOWER_DOCK,
        {"name": {"value": "test lawn mower"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == LawnMowerService.DOCK
    assert call.data == {"entity_id": entity_id}


async def test_stop_lawn_mower_without_name(hass: HomeAssistant) -> None:
    """Test stopping a lawn mower without specifying the name."""
    await lawn_mower_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_lawn_mower"
    hass.states.async_set(
        entity_id,
        LawnMowerActivity.MOWING,
        {EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.DOCK},
    )
    calls = async_mock_service(hass, DOMAIN, LawnMowerService.DOCK)

    response = await intent.async_handle(
        hass, "test", lawn_mower_intent.INTENT_LANW_MOWER_DOCK, {}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == LawnMowerService.DOCK
    assert call.data == {"entity_id": entity_id}


SINGLE_DEFAULT_TARGET_INTENTS = [
    (
        lawn_mower_intent.INTENT_LANW_MOWER_START_MOWING,
        LawnMowerEntityFeature.START_MOWING,
        LawnMowerService.START_MOWING,
    ),
    (
        lawn_mower_intent.INTENT_LANW_MOWER_DOCK,
        LawnMowerEntityFeature.DOCK,
        LawnMowerService.DOCK,
    ),
]


@pytest.mark.parametrize(
    ("intent_type", "feature", "service"), SINGLE_DEFAULT_TARGET_INTENTS
)
async def test_without_name_refuses_several_lawn_mowers(
    hass: HomeAssistant,
    intent_type: str,
    feature: LawnMowerEntityFeature,
    service: str,
) -> None:
    """Test that a call without a target does not control all lawn mowers."""
    await lawn_mower_intent.async_setup_intents(hass)

    for name in ("front", "back"):
        hass.states.async_set(
            f"{DOMAIN}.{name}",
            LawnMowerActivity.DOCKED,
            {EntityStateAttribute.SUPPORTED_FEATURES: feature},
        )
    calls = async_mock_service(hass, DOMAIN, service)

    with pytest.raises(intent.MatchFailedError) as err:
        await intent.async_handle(hass, "test", intent_type, {})
    await hass.async_block_till_done()

    assert err.value.result.no_match_reason is intent.MatchFailedReason.MULTIPLE_TARGETS
    assert len(calls) == 0


@pytest.mark.parametrize(
    ("intent_type", "feature", "service"), SINGLE_DEFAULT_TARGET_INTENTS
)
async def test_without_name_uses_lawn_mower_in_preferred_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    intent_type: str,
    feature: LawnMowerEntityFeature,
    service: str,
) -> None:
    """Test that the area of the caller selects one of several lawn mowers."""
    await lawn_mower_intent.async_setup_intents(hass)

    entity_ids = {}
    for name in ("front", "back"):
        area = area_registry.async_create(name)
        entry = entity_registry.async_get_or_create(DOMAIN, "test", name)
        entity_registry.async_update_entity(entry.entity_id, area_id=area.id)
        hass.states.async_set(
            entry.entity_id,
            LawnMowerActivity.DOCKED,
            {EntityStateAttribute.SUPPORTED_FEATURES: feature},
        )
        entity_ids[area.id] = entry.entity_id
    calls = async_mock_service(hass, DOMAIN, service)

    area_id = next(iter(entity_ids))
    response = await intent.async_handle(
        hass, "test", intent_type, {"preferred_area_id": {"value": area_id}}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": entity_ids[area_id]}


@pytest.mark.parametrize(
    ("intent_type", "feature", "service"), SINGLE_DEFAULT_TARGET_INTENTS
)
async def test_name_all_targets_all_lawn_mowers(
    hass: HomeAssistant,
    intent_type: str,
    feature: LawnMowerEntityFeature,
    service: str,
) -> None:
    """Test that the name "all" still targets all lawn mowers."""
    await lawn_mower_intent.async_setup_intents(hass)

    entity_ids = {f"{DOMAIN}.front", f"{DOMAIN}.back"}
    for entity_id in entity_ids:
        hass.states.async_set(
            entity_id,
            LawnMowerActivity.DOCKED,
            {EntityStateAttribute.SUPPORTED_FEATURES: feature},
        )
    calls = async_mock_service(hass, DOMAIN, service)

    response = await intent.async_handle(
        hass, "test", intent_type, {"name": {"value": "all"}}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert {call.data["entity_id"] for call in calls} == entity_ids
