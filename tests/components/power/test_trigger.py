"""Test power trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.power.trigger import TRIGGERS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityStateAttribute, UnitOfPower

_POWER_UNIT_ATTRIBUTES = {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT}


_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}

_WATT_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {"number": 50, "unit_of_measurement": "W"},
    }
}


class TestPowerTriggers(EntityTriggerTests):
    """Test the power triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "changed": TargetSupport.STANDARD,
        "crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("power.changed", _CHANGED_THRESHOLD, False, False),
        ("power.crossed_threshold", _WATT_CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "sensor": [
            *parametrize_numerical_state_value_changed_trigger_states(
                "power.changed",
                device_class=SensorDeviceClass.POWER,
                threshold_unit=UnitOfPower.WATT,
                unit_attributes=_POWER_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "power.crossed_threshold",
                device_class=SensorDeviceClass.POWER,
                threshold_unit=UnitOfPower.WATT,
                unit_attributes=_POWER_UNIT_ATTRIBUTES,
            ),
        ],
    }
