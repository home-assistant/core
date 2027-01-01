"""Test vibration trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.vibration.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute


class TestVibrationTriggers(EntityTriggerTests):
    """Test the vibration triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "detected": TargetSupport.STANDARD,
        "cleared": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("vibration.detected", {}, True, True),
        ("vibration.cleared", {}, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="vibration.detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.VIBRATION
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="vibration.cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.VIBRATION
                },
                trigger_from_none=False,
            ),
        ],
    }
