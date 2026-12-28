"""Test battery conditions."""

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

from homeassistant.components.battery.condition import CONDITIONS
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

_BATTERY_UNIT_ATTRS = {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}


@pytest.fixture
async def target_binary_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple binary sensor entities associated with different targets."""
    return await target_entities(
        hass, "binary_sensor", entity_category=EntityCategory.DIAGNOSTIC
    )


@pytest.fixture
async def target_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple sensor entities associated with different targets."""
    return await target_entities(
        hass, "sensor", entity_category=EntityCategory.DIAGNOSTIC
    )


_LEVEL_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}


_CONDITION_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "is_low": TargetSupport.STANDARD,
    "is_not_low": TargetSupport.STANDARD,
    "is_charging": TargetSupport.STANDARD,
    "is_not_charging": TargetSupport.STANDARD,
    "is_level": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("condition_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("battery.is_low", {}, True, True),
        ("battery.is_not_low", {}, True, True),
        ("battery.is_charging", {}, True, True),
        ("battery.is_not_charging", {}, True, True),
        ("battery.is_level", _LEVEL_THRESHOLD, True, True),
    ],
)
async def test_battery_condition_options_validation(
    hass: HomeAssistant,
    condition_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that battery conditions support the expected options."""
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
            condition="battery.is_low",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
        ),
        *parametrize_condition_states_any(
            condition="battery.is_not_low",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
        ),
        *parametrize_condition_states_any(
            condition="battery.is_charging",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
        ),
        *parametrize_condition_states_any(
            condition="battery.is_not_charging",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
        ),
    ],
)
async def test_battery_binary_condition_behavior_any(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the battery binary conditions with 'any' behavior."""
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
            condition="battery.is_low",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
        ),
        *parametrize_condition_states_all(
            condition="battery.is_not_low",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
        ),
        *parametrize_condition_states_all(
            condition="battery.is_charging",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
        ),
        *parametrize_condition_states_all(
            condition="battery.is_not_charging",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
        ),
    ],
)
async def test_battery_binary_condition_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the battery binary conditions with 'all' behavior."""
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
        "battery.is_level",
        device_class="battery",
        unit_attributes=_BATTERY_UNIT_ATTRS,
    ),
)
async def test_battery_is_level_condition_behavior_any(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the battery is_level condition with 'any' behavior."""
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
        "battery.is_level",
        device_class="battery",
        unit_attributes=_BATTERY_UNIT_ATTRS,
    ),
)
async def test_battery_is_level_condition_behavior_all(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the battery is_level condition with 'all' behavior."""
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
