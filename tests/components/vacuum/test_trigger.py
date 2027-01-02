"""Test vacuum triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    other_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.vacuum import VacuumActivity
from homeassistant.components.vacuum.trigger import TRIGGERS


class TestVacuumTriggers(EntityTriggerTests):
    """Test the vacuum triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "returned_to_dock": TargetSupport.STANDARD,
        "errored": TargetSupport.STANDARD,
        "paused_cleaning": TargetSupport.STANDARD,
        "started_cleaning": TargetSupport.STANDARD,
        "started_returning": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("vacuum.returned_to_dock", {}, True, True),
        ("vacuum.errored", {}, True, True),
        ("vacuum.paused_cleaning", {}, True, True),
        ("vacuum.started_cleaning", {}, True, True),
        ("vacuum.started_returning", {}, True, True),
    ]
    TRIGGER_STATES = {
        "vacuum": [
            *parametrize_trigger_states(
                trigger="vacuum.returned_to_dock",
                target_states=[VacuumActivity.DOCKED],
                other_states=other_states(VacuumActivity.DOCKED),
            ),
            *parametrize_trigger_states(
                trigger="vacuum.errored",
                target_states=[VacuumActivity.ERROR],
                other_states=other_states(VacuumActivity.ERROR),
            ),
            *parametrize_trigger_states(
                trigger="vacuum.paused_cleaning",
                target_states=[VacuumActivity.PAUSED],
                other_states=other_states(VacuumActivity.PAUSED),
            ),
            *parametrize_trigger_states(
                trigger="vacuum.started_cleaning",
                target_states=[VacuumActivity.CLEANING],
                other_states=other_states(VacuumActivity.CLEANING),
            ),
            *parametrize_trigger_states(
                trigger="vacuum.started_returning",
                target_states=[VacuumActivity.RETURNING],
                other_states=other_states(VacuumActivity.RETURNING),
            ),
        ],
    }
