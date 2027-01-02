"""Test lawn mower triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    other_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.lawn_mower import LawnMowerActivity
from homeassistant.components.lawn_mower.trigger import TRIGGERS


class TestLawnMowerTriggers(EntityTriggerTests):
    """Test the lawn mower triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "returned_to_dock": TargetSupport.STANDARD,
        "errored": TargetSupport.STANDARD,
        "paused_mowing": TargetSupport.STANDARD,
        "started_mowing": TargetSupport.STANDARD,
        "started_returning": TargetSupport.STANDARD,
        "became_idle": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("lawn_mower.returned_to_dock", {}, True, True),
        ("lawn_mower.errored", {}, True, True),
        ("lawn_mower.paused_mowing", {}, True, True),
        ("lawn_mower.started_mowing", {}, True, True),
        ("lawn_mower.started_returning", {}, True, True),
        ("lawn_mower.became_idle", {}, True, True),
    ]
    TRIGGER_STATES = {
        "lawn_mower": [
            *parametrize_trigger_states(
                trigger="lawn_mower.returned_to_dock",
                target_states=[LawnMowerActivity.DOCKED],
                other_states=other_states(LawnMowerActivity.DOCKED),
            ),
            *parametrize_trigger_states(
                trigger="lawn_mower.errored",
                target_states=[LawnMowerActivity.ERROR],
                other_states=other_states(LawnMowerActivity.ERROR),
            ),
            *parametrize_trigger_states(
                trigger="lawn_mower.paused_mowing",
                target_states=[LawnMowerActivity.PAUSED],
                other_states=other_states(LawnMowerActivity.PAUSED),
            ),
            *parametrize_trigger_states(
                trigger="lawn_mower.started_mowing",
                target_states=[LawnMowerActivity.MOWING],
                other_states=other_states(LawnMowerActivity.MOWING),
            ),
            *parametrize_trigger_states(
                trigger="lawn_mower.started_returning",
                target_states=[LawnMowerActivity.RETURNING],
                other_states=other_states(LawnMowerActivity.RETURNING),
            ),
            *parametrize_trigger_states(
                trigger="lawn_mower.became_idle",
                target_states=[LawnMowerActivity.IDLE],
                other_states=other_states(LawnMowerActivity.IDLE),
            ),
        ],
    }
