"""Test garage_door conditions."""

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
from homeassistant.components.garage_door.condition import CONDITIONS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant


@pytest.fixture
async def target_binary_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple binary sensor entities associated with different targets."""
    return await target_entities(hass, "binary_sensor")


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
        ("garage_door.is_closed", {}, True, True),
        ("garage_door.is_open", {}, True, True),
    ],
)
async def test_garage_door_condition_options_validation(
    hass: HomeAssistant,
    condition_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that garage_door conditions support the expected options."""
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


# --- binary_sensor tests ---


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_any(
            condition="garage_door.is_open",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "garage_door"
            },
        ),
        *parametrize_condition_states_any(
            condition="garage_door.is_closed",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "garage_door"
            },
        ),
    ],
)
async def test_garage_door_binary_sensor_condition_behavior_any(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test garage_door condition for binary_sensor with 'any' behavior."""
    await assert_condition_behavior_any(
        hass,
        target_entities=target_binary_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_all(
            condition="garage_door.is_open",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "garage_door"
            },
        ),
        *parametrize_condition_states_all(
            condition="garage_door.is_closed",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "garage_door"
            },
        ),
    ],
)
async def test_garage_door_binary_sensor_condition_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test garage_door condition for binary_sensor with 'all' behavior."""
    await assert_condition_behavior_all(
        hass,
        target_entities=target_binary_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


# --- cover tests ---


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("cover"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_any(
            condition="garage_door.is_open",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "garage"},
        ),
        *parametrize_condition_states_any(
            condition="garage_door.is_closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "garage"},
        ),
    ],
)
async def test_garage_door_cover_condition_behavior_any(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test garage_door condition for cover entities with 'any' behavior."""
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
            condition="garage_door.is_open",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "garage"},
        ),
        *parametrize_condition_states_all(
            condition="garage_door.is_closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "garage"},
        ),
    ],
)
async def test_garage_door_cover_condition_behavior_all(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test garage_door condition for cover entities with 'all' behavior."""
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


# --- Cross-domain device class exclusion test ---


@pytest.mark.parametrize(
    (
        "condition_key",
        "binary_sensor_matching",
        "binary_sensor_non_matching",
        "cover_matching",
        "cover_matching_is_closed",
        "cover_non_matching",
        "cover_non_matching_is_closed",
    ),
    [
        (
            "garage_door.is_open",
            STATE_ON,
            STATE_OFF,
            CoverState.OPEN,
            False,
            CoverState.CLOSED,
            True,
        ),
        (
            "garage_door.is_closed",
            STATE_OFF,
            STATE_ON,
            CoverState.CLOSED,
            True,
            CoverState.OPEN,
            False,
        ),
    ],
)
async def test_garage_door_condition_excludes_non_garage_door_device_class(
    hass: HomeAssistant,
    condition_key: str,
    binary_sensor_matching: str,
    binary_sensor_non_matching: str,
    cover_matching: str,
    cover_matching_is_closed: bool,
    cover_non_matching: str,
    cover_non_matching_is_closed: bool,
) -> None:
    """Test garage_door condition excludes entities without device_class garage_door."""
    entity_id_garage_door = "binary_sensor.test_garage_door"
    entity_id_window = "binary_sensor.test_window"
    entity_id_cover_garage = "cover.test_garage"
    entity_id_cover_door = "cover.test_door"

    all_entities = [
        entity_id_garage_door,
        entity_id_window,
        entity_id_cover_garage,
        entity_id_cover_door,
    ]

    # Set matching states on all entities
    hass.states.async_set(
        entity_id_garage_door,
        binary_sensor_matching,
        {EntityStateAttribute.DEVICE_CLASS: "garage_door"},
    )
    hass.states.async_set(
        entity_id_window,
        binary_sensor_matching,
        {EntityStateAttribute.DEVICE_CLASS: "window"},
    )
    hass.states.async_set(
        entity_id_cover_garage,
        cover_matching,
        {
            EntityStateAttribute.DEVICE_CLASS: "garage",
            CoverEntityStateAttribute.IS_CLOSED: cover_matching_is_closed,
        },
    )
    hass.states.async_set(
        entity_id_cover_door,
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
        target={TargetKey.ENTITY_ID: all_entities},
        behavior="any",
    )

    # Matching entities in matching state - condition should be True
    assert condition_any.async_check() is True

    # Set matching entities to non-matching state
    hass.states.async_set(
        entity_id_garage_door,
        binary_sensor_non_matching,
        {EntityStateAttribute.DEVICE_CLASS: "garage_door"},
    )
    hass.states.async_set(
        entity_id_cover_garage,
        cover_non_matching,
        {
            EntityStateAttribute.DEVICE_CLASS: "garage",
            CoverEntityStateAttribute.IS_CLOSED: cover_non_matching_is_closed,
        },
    )
    await hass.async_block_till_done()

    # Wrong device class entities still in matching state, but should be excluded
    assert condition_any.async_check() is False
