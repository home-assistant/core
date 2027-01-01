"""Test illuminance conditions."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    ConditionStateDescription,
    TargetSupport,
    assert_condition_behavior_all,
    assert_condition_behavior_any,
    assert_condition_options_supported,
    assert_conditions_target_support,
    parametrize_condition_states_all,
    parametrize_condition_states_any,
    parametrize_numerical_condition_above_below_all,
    parametrize_numerical_condition_above_below_any,
    parametrize_target_entities,
    target_entities,
)

from homeassistant.components.illuminance.condition import CONDITIONS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute
from homeassistant.core import HomeAssistant

_ILLUMINANCE_UNIT_ATTRS = {EntityStateAttribute.UNIT_OF_MEASUREMENT: "lx"}


@pytest.fixture
async def target_binary_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple binary sensor entities associated with different targets."""
    return await target_entities(hass, "binary_sensor")


@pytest.fixture
async def target_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple sensor entities associated with different targets."""
    return await target_entities(hass, "sensor")


_ILLUMINANCE_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}


_CONDITION_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "is_detected": TargetSupport.STANDARD,
    "is_not_detected": TargetSupport.STANDARD,
    "is_value": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("condition_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("illuminance.is_detected", {}, True, True),
        ("illuminance.is_not_detected", {}, True, True),
        ("illuminance.is_value", _ILLUMINANCE_THRESHOLD, True, True),
    ],
)
async def test_illuminance_condition_options_validation(
    hass: HomeAssistant,
    condition_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that illuminance conditions support the expected options."""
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
            condition="illuminance.is_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "light"},
        ),
        *parametrize_condition_states_any(
            condition="illuminance.is_not_detected",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "light"},
        ),
    ],
)
async def test_illuminance_binary_condition_behavior_any(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the illuminance binary conditions with 'any' behavior."""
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
            condition="illuminance.is_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "light"},
        ),
        *parametrize_condition_states_all(
            condition="illuminance.is_not_detected",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "light"},
        ),
    ],
)
async def test_illuminance_binary_condition_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the illuminance binary conditions with 'all' behavior."""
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


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    parametrize_numerical_condition_above_below_any(
        "illuminance.is_value",
        device_class="illuminance",
        unit_attributes=_ILLUMINANCE_UNIT_ATTRS,
    ),
)
async def test_illuminance_value_condition_behavior_any(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the illuminance value condition with 'any' behavior."""
    await assert_condition_behavior_any(
        hass,
        target_entities=target_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    parametrize_numerical_condition_above_below_all(
        "illuminance.is_value",
        device_class="illuminance",
        unit_attributes=_ILLUMINANCE_UNIT_ATTRS,
    ),
)
async def test_illuminance_value_condition_behavior_all(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the illuminance value condition with 'all' behavior."""
    await assert_condition_behavior_all(
        hass,
        target_entities=target_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )
