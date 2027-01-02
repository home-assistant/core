"""Test battery triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.battery.trigger import TRIGGERS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityCategory,
    EntityStateAttribute,
)

_LEVEL_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_LEVEL_CROSSED_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}


class TestBatteryTriggers(EntityTriggerTests):
    """Test the battery triggers."""

    TRIGGERS = TRIGGERS
    ENTITY_CATEGORY = EntityCategory.DIAGNOSTIC
    TARGET_SUPPORT = {
        "became_low": TargetSupport.STANDARD,
        "no_longer_low": TargetSupport.STANDARD,
        "started_charging": TargetSupport.STANDARD,
        "stopped_charging": TargetSupport.STANDARD,
        "level_changed": TargetSupport.STANDARD,
        "level_crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("battery.became_low", {}, True, True),
        ("battery.no_longer_low", {}, True, True),
        ("battery.started_charging", {}, True, True),
        ("battery.stopped_charging", {}, True, True),
        ("battery.level_changed", _LEVEL_CHANGED_THRESHOLD, False, False),
        ("battery.level_crossed_threshold", _LEVEL_CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="battery.became_low",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: "battery"
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="battery.no_longer_low",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: "battery"
                },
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
        "sensor": [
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
    }
