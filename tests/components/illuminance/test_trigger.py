"""Test illuminance trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.illuminance.trigger import TRIGGERS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import LIGHT_LUX, STATE_OFF, STATE_ON, EntityStateAttribute

_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_CROSSED_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}


class TestIlluminanceTriggers(EntityTriggerTests):
    """Test the illuminance triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "detected": TargetSupport.STANDARD,
        "cleared": TargetSupport.STANDARD,
        "changed": TargetSupport.STANDARD,
        "crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("illuminance.detected", {}, True, True),
        ("illuminance.cleared", {}, True, True),
        ("illuminance.changed", _CHANGED_THRESHOLD, False, False),
        ("illuminance.crossed_threshold", _CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="illuminance.detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.LIGHT
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="illuminance.cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.LIGHT
                },
                trigger_from_none=False,
            ),
        ],
        "sensor": [
            *parametrize_numerical_state_value_changed_trigger_states(
                "illuminance.changed",
                device_class=SensorDeviceClass.ILLUMINANCE,
                unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: LIGHT_LUX},
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "illuminance.crossed_threshold",
                device_class=SensorDeviceClass.ILLUMINANCE,
                unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: LIGHT_LUX},
            ),
        ],
    }
