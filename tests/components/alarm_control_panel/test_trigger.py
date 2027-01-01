"""Test alarm control panel triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    other_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.components.alarm_control_panel.trigger import TRIGGERS
from homeassistant.const import EntityStateAttribute


class TestAlarmControlPanelTriggers(EntityTriggerTests):
    """Test the alarm control panel triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "armed": TargetSupport.STANDARD,
        "armed_away": TargetSupport.STANDARD,
        "armed_home": TargetSupport.STANDARD,
        "armed_night": TargetSupport.STANDARD,
        "armed_vacation": TargetSupport.STANDARD,
        "disarmed": TargetSupport.STANDARD,
        "triggered": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("alarm_control_panel.armed", {}, True, True),
        ("alarm_control_panel.armed_away", {}, True, True),
        ("alarm_control_panel.armed_home", {}, True, True),
        ("alarm_control_panel.armed_night", {}, True, True),
        ("alarm_control_panel.armed_vacation", {}, True, True),
        ("alarm_control_panel.disarmed", {}, True, True),
        ("alarm_control_panel.triggered", {}, True, True),
    ]
    TRIGGER_STATES = {
        "alarm_control_panel": [
            *parametrize_trigger_states(
                trigger="alarm_control_panel.armed",
                target_states=[
                    AlarmControlPanelState.ARMED_AWAY,
                    AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
                    AlarmControlPanelState.ARMED_HOME,
                    AlarmControlPanelState.ARMED_NIGHT,
                    AlarmControlPanelState.ARMED_VACATION,
                ],
                other_states=[
                    AlarmControlPanelState.ARMING,
                    AlarmControlPanelState.DISARMED,
                    AlarmControlPanelState.DISARMING,
                    AlarmControlPanelState.PENDING,
                    AlarmControlPanelState.TRIGGERED,
                ],
            ),
            *parametrize_trigger_states(
                trigger="alarm_control_panel.armed_away",
                target_states=[AlarmControlPanelState.ARMED_AWAY],
                other_states=other_states(AlarmControlPanelState.ARMED_AWAY),
                required_filter_attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: AlarmControlPanelEntityFeature.ARM_AWAY
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="alarm_control_panel.armed_home",
                target_states=[AlarmControlPanelState.ARMED_HOME],
                other_states=other_states(AlarmControlPanelState.ARMED_HOME),
                required_filter_attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: AlarmControlPanelEntityFeature.ARM_HOME
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="alarm_control_panel.armed_night",
                target_states=[AlarmControlPanelState.ARMED_NIGHT],
                other_states=other_states(AlarmControlPanelState.ARMED_NIGHT),
                required_filter_attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: AlarmControlPanelEntityFeature.ARM_NIGHT
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="alarm_control_panel.armed_vacation",
                target_states=[AlarmControlPanelState.ARMED_VACATION],
                other_states=other_states(AlarmControlPanelState.ARMED_VACATION),
                required_filter_attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: AlarmControlPanelEntityFeature.ARM_VACATION
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="alarm_control_panel.disarmed",
                target_states=[AlarmControlPanelState.DISARMED],
                other_states=other_states(AlarmControlPanelState.DISARMED),
            ),
            *parametrize_trigger_states(
                trigger="alarm_control_panel.triggered",
                target_states=[AlarmControlPanelState.TRIGGERED],
                other_states=other_states(AlarmControlPanelState.TRIGGERED),
            ),
        ]
    }
