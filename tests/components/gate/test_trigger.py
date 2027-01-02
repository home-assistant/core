"""Test gate trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntityStateAttribute,
    CoverState,
)
from homeassistant.components.gate.trigger import TRIGGERS
from homeassistant.const import EntityStateAttribute


class TestGateTriggers(EntityTriggerTests):
    """Test the gate triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "opened": TargetSupport.STANDARD,
        "closed": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("gate.closed", {}, True, True),
        ("gate.opened", {}, True, True),
    ]
    TRIGGER_STATES = {
        "cover": [
            *parametrize_trigger_states(
                trigger="gate.opened",
                target_states=[
                    (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                    (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                ],
                other_states=[
                    (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                    (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
                ],
                extra_invalid_states=[
                    (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                    (CoverState.OPEN, {}),
                ],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="gate.closed",
                target_states=[
                    (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                    (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
                ],
                other_states=[
                    (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                    (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                    (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                ],
                extra_invalid_states=[
                    (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                    (CoverState.OPEN, {}),
                ],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
                },
                trigger_from_none=False,
            ),
        ],
    }
