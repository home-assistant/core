"""Test moisture trigger."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    assert_trigger_ignores_limit_entities_with_wrong_unit,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.moisture.trigger import TRIGGERS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute
from homeassistant.core import HomeAssistant

_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_CROSSED_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}


class TestMoistureTriggers(EntityTriggerTests):
    """Test the moisture triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "detected": TargetSupport.STANDARD,
        "cleared": TargetSupport.STANDARD,
        "changed": TargetSupport.STANDARD,
        "crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("moisture.detected", {}, True, True),
        ("moisture.cleared", {}, True, True),
        ("moisture.changed", _CHANGED_THRESHOLD, False, False),
        ("moisture.crossed_threshold", _CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="moisture.detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.MOISTURE
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="moisture.cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.MOISTURE
                },
                trigger_from_none=False,
            ),
        ],
        "sensor": [
            *parametrize_numerical_state_value_changed_trigger_states(
                "moisture.changed",
                device_class=SensorDeviceClass.MOISTURE,
                unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "moisture.crossed_threshold",
                device_class=SensorDeviceClass.MOISTURE,
                unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
            ),
        ],
    }


@pytest.mark.parametrize(
    ("trigger", "trigger_options", "limit_entities"),
    [
        (
            "moisture.changed",
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.moisture_above"},
                    "value_max": {"entity": "sensor.moisture_below"},
                },
            },
            ["sensor.moisture_above", "sensor.moisture_below"],
        ),
        (
            "moisture.crossed_threshold",
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.moisture_lower"},
                    "value_max": {"entity": "sensor.moisture_upper"},
                },
            },
            ["sensor.moisture_lower", "sensor.moisture_upper"],
        ),
    ],
)
async def test_moisture_trigger_ignores_limit_entity_with_wrong_unit(
    hass: HomeAssistant,
    trigger: str,
    trigger_options: dict[str, Any],
    limit_entities: list[str],
) -> None:
    """Test numerical triggers do not fire if limit entities have the wrong unit."""
    moisture_attrs = {
        EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.MOISTURE,
        EntityStateAttribute.UNIT_OF_MEASUREMENT: "%",
    }
    await assert_trigger_ignores_limit_entities_with_wrong_unit(
        hass,
        trigger=trigger,
        trigger_options=trigger_options,
        entity_id="sensor.test_moisture",
        reset_state={"state": "0", "attributes": moisture_attrs},
        trigger_state={"state": "50", "attributes": moisture_attrs},
        limit_entities=[
            (limit_entities[0], "10"),
            (limit_entities[1], "90"),
        ],
        correct_unit="%",
        wrong_unit="g/m³",
    )
