"""Test motion trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.motion.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute


class TestMotionTriggers(EntityTriggerTests):
    """Test the motion triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "detected": TargetSupport.STANDARD,
        "cleared": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("motion.detected", {}, True, True),
        ("motion.cleared", {}, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="motion.detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.MOTION
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="motion.cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.MOTION
                },
                trigger_from_none=False,
            ),
        ],
    }
