"""Test assist satellite triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    other_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.assist_satellite.entity import AssistSatelliteState
from homeassistant.components.assist_satellite.trigger import TRIGGERS


class TestAssistSatelliteTriggers(EntityTriggerTests):
    """Test the assist satellite triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "idle": TargetSupport.STANDARD,
        "listening": TargetSupport.STANDARD,
        "processing": TargetSupport.STANDARD,
        "responding": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("assist_satellite.idle", {}, True, True),
        ("assist_satellite.listening", {}, True, True),
        ("assist_satellite.processing", {}, True, True),
        ("assist_satellite.responding", {}, True, True),
    ]
    TRIGGER_STATES = {
        "assist_satellite": [
            *parametrize_trigger_states(
                trigger="assist_satellite.idle",
                target_states=[AssistSatelliteState.IDLE],
                other_states=other_states(AssistSatelliteState.IDLE),
            ),
            *parametrize_trigger_states(
                trigger="assist_satellite.listening",
                target_states=[AssistSatelliteState.LISTENING],
                other_states=other_states(AssistSatelliteState.LISTENING),
            ),
            *parametrize_trigger_states(
                trigger="assist_satellite.processing",
                target_states=[AssistSatelliteState.PROCESSING],
                other_states=other_states(AssistSatelliteState.PROCESSING),
            ),
            *parametrize_trigger_states(
                trigger="assist_satellite.responding",
                target_states=[AssistSatelliteState.RESPONDING],
                other_states=other_states(AssistSatelliteState.RESPONDING),
            ),
        ],
    }
