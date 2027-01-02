"""Test lock triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    other_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.lock import DOMAIN, LockState
from homeassistant.components.lock.trigger import TRIGGERS


class TestLockTriggers(EntityTriggerTests):
    """Test the lock triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "jammed": TargetSupport.STANDARD,
        "locked": TargetSupport.STANDARD,
        "opened": TargetSupport.STANDARD,
        "unlocked": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("lock.jammed", {}, True, True),
        ("lock.locked", {}, True, True),
        ("lock.opened", {}, True, True),
        ("lock.unlocked", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="lock.jammed",
                target_states=[LockState.JAMMED],
                other_states=other_states(LockState.JAMMED),
            ),
            *parametrize_trigger_states(
                trigger="lock.locked",
                target_states=[LockState.LOCKED],
                other_states=other_states(LockState.LOCKED),
            ),
            *parametrize_trigger_states(
                trigger="lock.opened",
                target_states=[LockState.OPEN],
                other_states=other_states(LockState.OPEN),
            ),
            *parametrize_trigger_states(
                trigger="lock.unlocked",
                target_states=[LockState.UNLOCKED],
                other_states=other_states(LockState.UNLOCKED),
            ),
        ],
    }
