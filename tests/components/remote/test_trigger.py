"""Test remote trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.remote import DOMAIN
from homeassistant.components.remote.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON


class TestRemoteTriggers(EntityTriggerTests):
    """Test the remote triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "turned_on": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("remote.turned_off", {}, True, True),
        ("remote.turned_on", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="remote.turned_on",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
            ),
            *parametrize_trigger_states(
                trigger="remote.turned_off",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
            ),
        ],
    }
