"""Test light trigger."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    assert_trigger_ignores_limit_entities_with_wrong_unit,
    parametrize_numerical_attribute_changed_trigger_states,
    parametrize_numerical_attribute_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.light import LightEntityStateAttribute
from homeassistant.components.light.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant

# Brightness is stored as a uint8 (0-255) but the trigger threshold is in
# percent (0-100). The generic numerical-attribute helpers feed values in
# the threshold's percent space and scale them by `attribute_value_scale`
# to land on the entity's storage values; for brightness that's
# 255/100 = 2.55 (so 0/50/60/100 -> 0/127.5/153/255).
_BRIGHTNESS_VALUE_SCALE = 255 / 100


_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_BRIGHTNESS_CROSSED_THRESHOLD = {
    "threshold": {"type": "above", "value": {"number": 50}}
}


class TestLightTriggers(EntityTriggerTests):
    """Test the light triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "brightness_changed": TargetSupport.STANDARD,
        "brightness_crossed_threshold": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
        "turned_on": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("light.turned_on", {}, True, True),
        ("light.turned_off", {}, True, True),
        ("light.brightness_changed", _CHANGED_THRESHOLD, False, False),
        (
            "light.brightness_crossed_threshold",
            _BRIGHTNESS_CROSSED_THRESHOLD,
            True,
            True,
        ),
    ]
    TRIGGER_STATES = {
        "light": [
            *parametrize_trigger_states(
                trigger="light.turned_on",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
            ),
            *parametrize_trigger_states(
                trigger="light.turned_off",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
            ),
            *parametrize_numerical_attribute_changed_trigger_states(
                "light.brightness_changed",
                STATE_ON,
                LightEntityStateAttribute.BRIGHTNESS,
                attribute_value_scale=_BRIGHTNESS_VALUE_SCALE,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "light.brightness_crossed_threshold",
                STATE_ON,
                LightEntityStateAttribute.BRIGHTNESS,
                attribute_value_scale=_BRIGHTNESS_VALUE_SCALE,
            ),
        ]
    }


@pytest.mark.parametrize(
    ("trigger", "trigger_options", "limit_entities"),
    [
        (
            "light.brightness_changed",
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.brightness_above"},
                    "value_max": {"entity": "sensor.brightness_below"},
                },
            },
            ["sensor.brightness_above", "sensor.brightness_below"],
        ),
        (
            "light.brightness_crossed_threshold",
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.brightness_lower"},
                    "value_max": {"entity": "sensor.brightness_upper"},
                },
            },
            ["sensor.brightness_lower", "sensor.brightness_upper"],
        ),
    ],
)
async def test_light_trigger_ignores_limit_entity_with_wrong_unit(
    hass: HomeAssistant,
    trigger: str,
    trigger_options: dict[str, Any],
    limit_entities: list[str],
) -> None:
    """Test numerical triggers do not fire if limit entities have the wrong unit."""
    await assert_trigger_ignores_limit_entities_with_wrong_unit(
        hass,
        trigger=trigger,
        trigger_options=trigger_options,
        entity_id="light.test_light",
        reset_state={
            "state": STATE_ON,
            "attributes": {LightEntityStateAttribute.BRIGHTNESS: 0},
        },
        trigger_state={
            "state": STATE_ON,
            "attributes": {LightEntityStateAttribute.BRIGHTNESS: 128},
        },
        limit_entities=[
            (limit_entities[0], "10"),
            (limit_entities[1], "90"),
        ],
        correct_unit="%",
        wrong_unit="lx",
    )
