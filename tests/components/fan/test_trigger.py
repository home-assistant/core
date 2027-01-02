"""Test fan trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.fan.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON


class TestFanTriggers(EntityTriggerTests):
    """Test the fan triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "turned_off": TargetSupport.STANDARD,
        "turned_on": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("fan.turned_on", {}, True, True),
        ("fan.turned_off", {}, True, True),
    ]
    TRIGGER_STATES = {
        "fan": [
            *parametrize_trigger_states(
                trigger="fan.turned_on",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
            ),
            *parametrize_trigger_states(
                trigger="fan.turned_off",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
            ),
        ],
    }
