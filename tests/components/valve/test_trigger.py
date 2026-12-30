"""Test valve trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.valve import DOMAIN, ValveEntityStateAttribute, ValveState
from homeassistant.components.valve.trigger import TRIGGERS


class TestValveTriggers(EntityTriggerTests):
    """Test the valve triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "closed": TargetSupport.STANDARD,
        "opened": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("valve.closed", {}, True, True),
        ("valve.opened", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="valve.closed",
                target_states=[
                    (ValveState.CLOSED, {ValveEntityStateAttribute.IS_CLOSED: True}),
                    (ValveState.CLOSING, {ValveEntityStateAttribute.IS_CLOSED: True}),
                    (ValveState.OPENING, {ValveEntityStateAttribute.IS_CLOSED: True}),
                ],
                other_states=[
                    (ValveState.CLOSING, {ValveEntityStateAttribute.IS_CLOSED: False}),
                    (ValveState.OPEN, {ValveEntityStateAttribute.IS_CLOSED: False}),
                    (ValveState.OPENING, {ValveEntityStateAttribute.IS_CLOSED: False}),
                ],
                extra_invalid_states=[
                    (ValveState.OPEN, {ValveEntityStateAttribute.IS_CLOSED: None}),
                    (ValveState.OPEN, {}),
                ],
            ),
            *parametrize_trigger_states(
                trigger="valve.opened",
                target_states=[
                    (ValveState.OPEN, {ValveEntityStateAttribute.IS_CLOSED: False}),
                    (ValveState.OPENING, {ValveEntityStateAttribute.IS_CLOSED: False}),
                    (ValveState.CLOSING, {ValveEntityStateAttribute.IS_CLOSED: False}),
                ],
                other_states=[
                    (ValveState.CLOSED, {ValveEntityStateAttribute.IS_CLOSED: True}),
                ],
                extra_invalid_states=[
                    (ValveState.CLOSED, {ValveEntityStateAttribute.IS_CLOSED: None}),
                    (ValveState.CLOSED, {}),
                ],
            ),
        ],
    }
