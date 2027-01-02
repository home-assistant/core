"""Test occupancy trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.occupancy.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute


class TestOccupancyTriggers(EntityTriggerTests):
    """Test the occupancy triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "detected": TargetSupport.STANDARD,
        "cleared": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("occupancy.detected", {}, True, True),
        ("occupancy.cleared", {}, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="occupancy.detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="occupancy.cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
                },
                trigger_from_none=False,
            ),
        ],
    }
