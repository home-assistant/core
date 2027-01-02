"""Test siren triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.siren import DOMAIN
from homeassistant.components.siren.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON


class TestSirenTriggers(EntityTriggerTests):
    """Test the siren triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "turned_on": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("siren.turned_off", {}, True, True),
        ("siren.turned_on", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="siren.turned_off",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
            ),
            *parametrize_trigger_states(
                trigger="siren.turned_on",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
            ),
        ],
    }
