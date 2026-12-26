"""Test occupancy conditions."""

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

from homeassistant.components.occupancy.condition import CONDITIONS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant


@pytest.fixture
async def target_binary_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple binary sensor entities associated with different targets."""
    return await target_entities(hass, "binary_sensor")


_CONDITION_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "is_detected": TargetSupport.STANDARD,
    "is_not_detected": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("condition_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("occupancy.is_detected", {}, True, True),
        ("occupancy.is_not_detected", {}, True, True),
    ],
)
async def test_occupancy_condition_options_validation(
    hass: HomeAssistant,
    condition_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that occupancy conditions support the expected options."""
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
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_any(
            condition="occupancy.is_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "occupancy"},
        ),
        *parametrize_condition_states_any(
            condition="occupancy.is_not_detected",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "occupancy"},
        ),
    ],
)
async def test_occupancy_binary_sensor_condition_behavior_any(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test occupancy condition for binary_sensor with 'any' behavior."""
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
            condition="occupancy.is_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "occupancy"},
        ),
        *parametrize_condition_states_all(
            condition="occupancy.is_not_detected",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "occupancy"},
        ),
    ],
)
async def test_occupancy_binary_sensor_condition_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test occupancy condition for binary_sensor with 'all' behavior."""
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


# --- Device class exclusion test ---


@pytest.mark.parametrize(
    (
        "condition_key",
        "state_matching",
        "state_non_matching",
    ),
    [
        (
            "occupancy.is_detected",
            STATE_ON,
            STATE_OFF,
        ),
        (
            "occupancy.is_not_detected",
            STATE_OFF,
            STATE_ON,
        ),
    ],
)
async def test_occupancy_condition_excludes_non_occupancy_device_class(
    hass: HomeAssistant,
    condition_key: str,
    state_matching: str,
    state_non_matching: str,
) -> None:
    """Test occupancy condition excludes entities without device_class occupancy."""
    entity_id_occupancy = "binary_sensor.test_occupancy"
    entity_id_motion = "binary_sensor.test_motion"

    # Set matching states on all entities
    hass.states.async_set(
        entity_id_occupancy,
        state_matching,
        {EntityStateAttribute.DEVICE_CLASS: "occupancy"},
    )
    hass.states.async_set(
        entity_id_motion, state_matching, {EntityStateAttribute.DEVICE_CLASS: "motion"}
    )
    await hass.async_block_till_done()

    condition_any = await create_target_condition(
        hass,
        condition=condition_key,
        target={TargetKey.ENTITY_ID: [entity_id_occupancy, entity_id_motion]},
        behavior="any",
    )

    # Matching entity in matching state - condition should be True
    assert condition_any.async_check() is True

    # Set matching entity to non-matching state
    hass.states.async_set(
        entity_id_occupancy,
        state_non_matching,
        {EntityStateAttribute.DEVICE_CLASS: "occupancy"},
    )
    await hass.async_block_till_done()

    # Wrong device class entity still in matching state, but should be excluded
    assert condition_any.async_check() is False
