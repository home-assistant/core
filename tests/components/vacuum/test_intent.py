"""The tests for the vacuum platform."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.vacuum import (
    DOMAIN,
    VacuumEntityFeature,
    VacuumService,
    intent as vacuum_intent,
)
from homeassistant.const import STATE_IDLE, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er, intent


async def test_start(hass: HomeAssistant) -> None:
    """Test HassVacuumStart intent."""
    await vacuum_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_vacuum"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START},
    )
    calls = async_mock_service(hass, DOMAIN, VacuumService.START)

    response = await intent.async_handle(
        hass,
        "test",
        vacuum_intent.INTENT_VACUUM_START,
        {"name": {"value": "test vacuum"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == VacuumService.START
    assert call.data == {"entity_id": entity_id}


async def test_start_without_name(hass: HomeAssistant) -> None:
    """Test HassVacuumStart intent without specifying the name."""
    await vacuum_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_vacuum"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START},
    )
    calls = async_mock_service(hass, DOMAIN, VacuumService.START)

    response = await intent.async_handle(
        hass, "test", vacuum_intent.INTENT_VACUUM_START, {}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == VacuumService.START
    assert call.data == {"entity_id": entity_id}


async def test_return_to_base(hass: HomeAssistant) -> None:
    """Test HassVacuumReturnToBase intent."""
    await vacuum_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_vacuum"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.RETURN_HOME},
    )
    calls = async_mock_service(hass, DOMAIN, VacuumService.RETURN_TO_BASE)

    response = await intent.async_handle(
        hass,
        "test",
        vacuum_intent.INTENT_VACUUM_RETURN_TO_BASE,
        {"name": {"value": "test vacuum"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == VacuumService.RETURN_TO_BASE
    assert call.data == {"entity_id": entity_id}


async def test_return_to_base_without_name(hass: HomeAssistant) -> None:
    """Test HassVacuumReturnToBase intent without specifying the name."""
    await vacuum_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_vacuum"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.RETURN_HOME},
    )
    calls = async_mock_service(hass, DOMAIN, VacuumService.RETURN_TO_BASE)

    response = await intent.async_handle(
        hass, "test", vacuum_intent.INTENT_VACUUM_RETURN_TO_BASE, {}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == VacuumService.RETURN_TO_BASE
    assert call.data == {"entity_id": entity_id}


SINGLE_DEFAULT_TARGET_INTENTS = [
    (
        vacuum_intent.INTENT_VACUUM_START,
        VacuumEntityFeature.START,
        VacuumService.START,
    ),
    (
        vacuum_intent.INTENT_VACUUM_RETURN_TO_BASE,
        VacuumEntityFeature.RETURN_HOME,
        VacuumService.RETURN_TO_BASE,
    ),
]


@pytest.mark.parametrize(
    ("intent_type", "feature", "service"), SINGLE_DEFAULT_TARGET_INTENTS
)
async def test_without_name_refuses_several_vacuums(
    hass: HomeAssistant,
    intent_type: str,
    feature: VacuumEntityFeature,
    service: str,
) -> None:
    """Test that a call without a target does not start all vacuums."""
    await vacuum_intent.async_setup_intents(hass)

    for name in ("upstairs", "downstairs"):
        hass.states.async_set(
            f"{DOMAIN}.{name}",
            STATE_IDLE,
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
async def test_without_name_uses_vacuum_in_preferred_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    intent_type: str,
    feature: VacuumEntityFeature,
    service: str,
) -> None:
    """Test that the area of the caller selects one of several vacuums."""
    await vacuum_intent.async_setup_intents(hass)

    entity_ids = {}
    for name in ("upstairs", "downstairs"):
        area = area_registry.async_create(name)
        entry = entity_registry.async_get_or_create(DOMAIN, "test", name)
        entity_registry.async_update_entity(entry.entity_id, area_id=area.id)
        hass.states.async_set(
            entry.entity_id,
            STATE_IDLE,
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
async def test_name_all_targets_all_vacuums(
    hass: HomeAssistant,
    intent_type: str,
    feature: VacuumEntityFeature,
    service: str,
) -> None:
    """Test that the name "all" still targets all vacuums."""
    await vacuum_intent.async_setup_intents(hass)

    entity_ids = {f"{DOMAIN}.upstairs", f"{DOMAIN}.downstairs"}
    for entity_id in entity_ids:
        hass.states.async_set(
            entity_id,
            STATE_IDLE,
            {EntityStateAttribute.SUPPORTED_FEATURES: feature},
        )
    calls = async_mock_service(hass, DOMAIN, service)

    response = await intent.async_handle(
        hass, "test", intent_type, {"name": {"value": "all"}}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert {call.data["entity_id"] for call in calls} == entity_ids


async def test_clean_area(hass: HomeAssistant, area_registry: ar.AreaRegistry) -> None:
    """Test HassVacuumCleanArea intent."""
    await vacuum_intent.async_setup_intents(hass)

    kitchen = area_registry.async_create("Kitchen")

    vacuum_1 = f"{DOMAIN}.vacuum_1"
    vacuum_2 = f"{DOMAIN}.vacuum_2"
    for entity_id in (vacuum_1, vacuum_2):
        hass.states.async_set(
            entity_id,
            STATE_IDLE,
            {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.CLEAN_AREA},
        )
    calls = async_mock_service(hass, DOMAIN, VacuumService.CLEAN_AREA)

    # Without name: all vacuums receive the service call
    response = await intent.async_handle(
        hass,
        "test",
        vacuum_intent.INTENT_VACUUM_CLEAN_AREA,
        {"area": {"value": "Kitchen"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert set(calls[0].data["entity_id"]) == {vacuum_1, vacuum_2}
    assert calls[0].data["cleaning_area_id"] == [kitchen.id]

    assert len(response.success_results) == 3
    assert response.success_results[0].type == intent.IntentResponseTargetType.AREA
    assert response.success_results[0].id == kitchen.id
    assert all(
        t.type == intent.IntentResponseTargetType.ENTITY
        for t in response.success_results[1:]
    )
    assert {t.id for t in response.success_results[1:]} == {vacuum_1, vacuum_2}

    # With name: only the named vacuum receives the call
    calls.clear()
    response = await intent.async_handle(
        hass,
        "test",
        vacuum_intent.INTENT_VACUUM_CLEAN_AREA,
        {"name": {"value": "vacuum 1"}, "area": {"value": "Kitchen"}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {
        "entity_id": [vacuum_1],
        "cleaning_area_id": [kitchen.id],
    }


async def test_clean_area_no_matching_vacuum(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test HassVacuumCleanArea intent with no matching vacuum."""
    await vacuum_intent.async_setup_intents(hass)

    area_registry.async_create("Kitchen")

    # No vacuums at all
    with pytest.raises(intent.MatchFailedError) as err:
        await intent.async_handle(
            hass,
            "test",
            vacuum_intent.INTENT_VACUUM_CLEAN_AREA,
            {"area": {"value": "Kitchen"}},
        )
    assert err.value.result.no_match_reason is intent.MatchFailedReason.DOMAIN

    # Vacuum without CLEAN_AREA feature
    hass.states.async_set(
        f"{DOMAIN}.test_vacuum",
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START},
    )

    with pytest.raises(intent.MatchFailedError) as err:
        await intent.async_handle(
            hass,
            "test",
            vacuum_intent.INTENT_VACUUM_CLEAN_AREA,
            {"area": {"value": "Kitchen"}},
        )
    assert err.value.result.no_match_reason is intent.MatchFailedReason.FEATURE


async def test_clean_area_invalid_area(hass: HomeAssistant) -> None:
    """Test HassVacuumCleanArea intent with an invalid area."""
    await vacuum_intent.async_setup_intents(hass)

    hass.states.async_set(
        f"{DOMAIN}.test_vacuum",
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.CLEAN_AREA},
    )

    with pytest.raises(intent.MatchFailedError) as err:
        await intent.async_handle(
            hass,
            "test",
            vacuum_intent.INTENT_VACUUM_CLEAN_AREA,
            {"area": {"value": "Nonexistent room"}},
        )
    assert err.value.result.no_match_reason is intent.MatchFailedReason.INVALID_AREA
    assert err.value.result.no_match_name == "Nonexistent room"


async def test_clean_area_service_failure(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test HassVacuumCleanArea intent when the service call fails."""
    await vacuum_intent.async_setup_intents(hass)

    area_registry.async_create("Kitchen")

    entity_id = f"{DOMAIN}.test_vacuum"
    hass.states.async_set(
        entity_id,
        STATE_IDLE,
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.CLEAN_AREA},
    )

    kitchen = area_registry.async_get_area_by_name("Kitchen")
    assert kitchen is not None

    with (
        patch(
            "homeassistant.core.ServiceRegistry.async_call",
            side_effect=RuntimeError("Service failed"),
        ),
        pytest.raises(intent.IntentHandleError) as err,
    ):
        await intent.async_handle(
            hass,
            "test",
            vacuum_intent.INTENT_VACUUM_CLEAN_AREA,
            {"area": {"value": "Kitchen"}},
        )

    assert str(err.value) == (
        f"Failed to call {VacuumService.CLEAN_AREA} for areas: ['{kitchen.id}']"
        f" with vacuums: ['{entity_id}']"
    )
