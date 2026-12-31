"""Test cover triggers."""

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
from homeassistant.components.cover.trigger import TRIGGERS
from homeassistant.const import EntityStateAttribute

DEVICE_CLASS_TRIGGERS = [
    (CoverDeviceClass.AWNING, "cover.awning_opened", "cover.awning_closed"),
    (CoverDeviceClass.BLIND, "cover.blind_opened", "cover.blind_closed"),
    (CoverDeviceClass.CURTAIN, "cover.curtain_opened", "cover.curtain_closed"),
    (CoverDeviceClass.SHADE, "cover.shade_opened", "cover.shade_closed"),
    (CoverDeviceClass.SHUTTER, "cover.shutter_opened", "cover.shutter_closed"),
]


class TestCoverTriggers(EntityTriggerTests):
    """Test the cover triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "awning_opened": TargetSupport.STANDARD,
        "awning_closed": TargetSupport.STANDARD,
        "blind_opened": TargetSupport.STANDARD,
        "blind_closed": TargetSupport.STANDARD,
        "curtain_opened": TargetSupport.STANDARD,
        "curtain_closed": TargetSupport.STANDARD,
        "shade_opened": TargetSupport.STANDARD,
        "shade_closed": TargetSupport.STANDARD,
        "shutter_opened": TargetSupport.STANDARD,
        "shutter_closed": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("cover.awning_closed", {}, True, True),
        ("cover.awning_opened", {}, True, True),
        ("cover.blind_closed", {}, True, True),
        ("cover.blind_opened", {}, True, True),
        ("cover.curtain_closed", {}, True, True),
        ("cover.curtain_opened", {}, True, True),
        ("cover.shade_closed", {}, True, True),
        ("cover.shade_opened", {}, True, True),
        ("cover.shutter_closed", {}, True, True),
        ("cover.shutter_opened", {}, True, True),
    ]
    TRIGGER_STATES = {
        "cover": [
            param
            for device_class, opened_key, closed_key in DEVICE_CLASS_TRIGGERS
            for param in (
                *parametrize_trigger_states(
                    trigger=opened_key,
                    target_states=[
                        (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                        (
                            CoverState.OPENING,
                            {CoverEntityStateAttribute.IS_CLOSED: False},
                        ),
                    ],
                    other_states=[
                        (
                            CoverState.CLOSED,
                            {CoverEntityStateAttribute.IS_CLOSED: True},
                        ),
                        (
                            CoverState.CLOSING,
                            {CoverEntityStateAttribute.IS_CLOSED: True},
                        ),
                    ],
                    extra_invalid_states=[
                        (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                        (CoverState.OPEN, {}),
                    ],
                    required_filter_attributes={
                        EntityStateAttribute.DEVICE_CLASS: device_class
                    },
                    trigger_from_none=False,
                ),
                *parametrize_trigger_states(
                    trigger=closed_key,
                    target_states=[
                        (
                            CoverState.CLOSED,
                            {CoverEntityStateAttribute.IS_CLOSED: True},
                        ),
                        (
                            CoverState.CLOSING,
                            {CoverEntityStateAttribute.IS_CLOSED: True},
                        ),
                    ],
                    other_states=[
                        (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                        (
                            CoverState.OPENING,
                            {CoverEntityStateAttribute.IS_CLOSED: False},
                        ),
                        (
                            CoverState.CLOSING,
                            {CoverEntityStateAttribute.IS_CLOSED: False},
                        ),
                    ],
                    extra_invalid_states=[
                        (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                        (CoverState.OPEN, {}),
                    ],
                    required_filter_attributes={
                        EntityStateAttribute.DEVICE_CLASS: device_class
                    },
                    trigger_from_none=False,
                ),
            )
        ],
    }
