"""Test battery triggers."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    TriggerStateDescription,
    assert_trigger_behavior_all,
    assert_trigger_behavior_each,
    assert_trigger_behavior_first,
    assert_trigger_options_supported,
    assert_triggers_target_support,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
    parametrize_target_entities,
    parametrize_trigger_states,
    target_entities,
)

from homeassistant.components.battery.trigger import TRIGGERS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant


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


_LEVEL_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_LEVEL_CROSSED_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}


_TRIGGER_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "became_low": TargetSupport.STANDARD,
    "no_longer_low": TargetSupport.STANDARD,
    "started_charging": TargetSupport.STANDARD,
    "stopped_charging": TargetSupport.STANDARD,
    "level_changed": TargetSupport.STANDARD,
    "level_crossed_threshold": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("trigger_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("battery.became_low", {}, True, True),
        ("battery.no_longer_low", {}, True, True),
        ("battery.started_charging", {}, True, True),
        ("battery.stopped_charging", {}, True, True),
        ("battery.level_changed", _LEVEL_CHANGED_THRESHOLD, False, False),
        ("battery.level_crossed_threshold", _LEVEL_CROSSED_THRESHOLD, True, True),
    ],
)
async def test_battery_trigger_options_validation(
    hass: HomeAssistant,
    trigger_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that battery triggers support the expected options."""
    await assert_trigger_options_supported(
        hass,
        trigger_key,
        base_options,
        supports_behavior=supports_behavior,
        supports_duration=supports_duration,
    )


def test_trigger_target_support() -> None:
    """Certify the trigger registry matches its declared target support."""
    assert_triggers_target_support(TRIGGERS, _TRIGGER_TARGET_SUPPORT)


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="battery.became_low",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.no_longer_low",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.started_charging",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.stopped_charging",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_battery_binary_sensor_trigger_behavior_each(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test the battery binary sensor triggers with 'each' behavior."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_binary_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="battery.became_low",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.no_longer_low",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.started_charging",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.stopped_charging",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_battery_binary_sensor_trigger_behavior_first(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test the battery binary sensor triggers with 'first' behavior."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_binary_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="battery.became_low",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.no_longer_low",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={EntityStateAttribute.DEVICE_CLASS: "battery"},
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.started_charging",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="battery.stopped_charging",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: "battery_charging"
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_battery_binary_sensor_trigger_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test the battery binary sensor triggers with 'all' behavior."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_binary_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_state_value_changed_trigger_states(
            "battery.level_changed",
            device_class=SensorDeviceClass.BATTERY,
            unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
        ),
        *parametrize_numerical_state_value_crossed_threshold_trigger_states(
            "battery.level_crossed_threshold",
            device_class=SensorDeviceClass.BATTERY,
            unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
        ),
    ],
)
async def test_battery_sensor_trigger_behavior_each(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test battery sensor triggers with 'each' behavior."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_state_value_crossed_threshold_trigger_states(
            "battery.level_crossed_threshold",
            device_class=SensorDeviceClass.BATTERY,
            unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
        ),
    ],
)
async def test_battery_level_crossed_threshold_sensor_behavior_first(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test trigger fires on the first sensor state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_state_value_crossed_threshold_trigger_states(
            "battery.level_crossed_threshold",
            device_class=SensorDeviceClass.BATTERY,
            unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
        ),
    ],
)
async def test_battery_level_crossed_threshold_sensor_behavior_all(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test trigger fires when all sensors have changed."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )
