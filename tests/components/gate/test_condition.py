"""Test gate conditions."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    ConditionStateDescription,
    TargetSupport,
    assert_condition_behavior_all,
    assert_condition_behavior_any,
    assert_condition_options_supported,
    assert_conditions_target_support,
    create_target_condition,
    parametrize_condition_states_all,
    parametrize_condition_states_any,
    parametrize_target_entities,
    target_entities,
)

from homeassistant.components.cover import CoverEntityStateAttribute, CoverState
from homeassistant.components.gate.condition import CONDITIONS
from homeassistant.const import EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant


@pytest.fixture
async def target_covers(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple cover entities associated with different targets."""
    return await target_entities(hass, "cover")


_CONDITION_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "is_closed": TargetSupport.STANDARD,
    "is_open": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("condition_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("gate.is_closed", {}, True, True),
        ("gate.is_open", {}, True, True),
    ],
)
async def test_gate_condition_options_validation(
    hass: HomeAssistant,
    condition_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that gate conditions support the expected options."""
    await assert_condition_options_supported(
        hass,
        condition_key,
        base_options,
        supports_behavior=supports_behavior,
        supports_duration=supports_duration,
    )


def test_condition_target_support() -> None:
    """Certify the condition registry matches its declared target support."""
    assert_conditions_target_support(CONDITIONS, _CONDITION_TARGET_SUPPORT)


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("cover"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_any(
            condition="gate.is_open",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "gate"},
        ),
        *parametrize_condition_states_any(
            condition="gate.is_closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "gate"},
        ),
    ],
)
async def test_gate_cover_condition_behavior_any(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test gate condition for cover entities with 'any' behavior."""
    await assert_condition_behavior_any(
        hass,
        target_entities=target_covers,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("cover"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_all(
            condition="gate.is_open",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "gate"},
        ),
        *parametrize_condition_states_all(
            condition="gate.is_closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "gate"},
        ),
    ],
)
async def test_gate_cover_condition_behavior_all(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test gate condition for cover entities with 'all' behavior."""
    await assert_condition_behavior_all(
        hass,
        target_entities=target_covers,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


# --- Device class exclusion test ---


@pytest.mark.parametrize(
    (
        "condition_key",
        "cover_matching",
        "cover_matching_is_closed",
        "cover_non_matching",
        "cover_non_matching_is_closed",
    ),
    [
        (
            "gate.is_open",
            CoverState.OPEN,
            False,
            CoverState.CLOSED,
            True,
        ),
        (
            "gate.is_closed",
            CoverState.CLOSED,
            True,
            CoverState.OPEN,
            False,
        ),
    ],
)
async def test_gate_condition_excludes_non_gate_device_class(
    hass: HomeAssistant,
    condition_key: str,
    cover_matching: str,
    cover_matching_is_closed: bool,
    cover_non_matching: str,
    cover_non_matching_is_closed: bool,
) -> None:
    """Test gate condition excludes entities without device_class gate."""
    entity_id_gate = "cover.test_gate"
    entity_id_door = "cover.test_door"

    # Set matching states on all entities
    hass.states.async_set(
        entity_id_gate,
        cover_matching,
        {
            EntityStateAttribute.DEVICE_CLASS: "gate",
            CoverEntityStateAttribute.IS_CLOSED: cover_matching_is_closed,
        },
    )
    hass.states.async_set(
        entity_id_door,
        cover_matching,
        {
            EntityStateAttribute.DEVICE_CLASS: "door",
            CoverEntityStateAttribute.IS_CLOSED: cover_matching_is_closed,
        },
    )
    await hass.async_block_till_done()

    condition_any = await create_target_condition(
        hass,
        condition=condition_key,
        target={TargetKey.ENTITY_ID: [entity_id_gate, entity_id_door]},
        behavior="any",
    )

    # Matching entity in matching state - condition should be True
    assert condition_any.async_check() is True

    # Set matching entity to non-matching state
    hass.states.async_set(
        entity_id_gate,
        cover_non_matching,
        {
            EntityStateAttribute.DEVICE_CLASS: "gate",
            CoverEntityStateAttribute.IS_CLOSED: cover_non_matching_is_closed,
        },
    )
    await hass.async_block_till_done()

    # Wrong device class entity still in matching state, but should be excluded
    assert condition_any.async_check() is False
