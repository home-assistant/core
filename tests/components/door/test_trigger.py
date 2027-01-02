"""Test door trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntityStateAttribute,
    CoverState,
)
from homeassistant.components.door.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute


class TestDoorTriggers(EntityTriggerTests):
    """Test the door triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "opened": TargetSupport.STANDARD,
        "closed": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("door.closed", {}, True, True),
        ("door.opened", {}, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="door.opened",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.DOOR
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="door.closed",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.DOOR
                },
                trigger_from_none=False,
            ),
        ],
        "cover": [
            *parametrize_trigger_states(
                trigger="door.opened",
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
                    EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.DOOR
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="door.closed",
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
                    EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.DOOR
                },
                trigger_from_none=False,
            ),
        ],
    }
