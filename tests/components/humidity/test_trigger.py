"""Test humidity trigger."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    assert_trigger_ignores_limit_entities_with_wrong_unit,
    parametrize_numerical_attribute_changed_trigger_states,
    parametrize_numerical_attribute_crossed_threshold_trigger_states,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.climate import ClimateEntityStateAttribute, HVACMode
from homeassistant.components.humidifier import HumidifierEntityStateAttribute
from homeassistant.components.humidity.trigger import TRIGGERS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.weather import WeatherEntityStateAttribute
from homeassistant.const import STATE_ON, EntityStateAttribute
from homeassistant.core import HomeAssistant

_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}

_PERCENT_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {"number": 50, "unit_of_measurement": "%"},
    }
}


class TestHumidityTriggers(EntityTriggerTests):
    """Test the humidity triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "changed": TargetSupport.STANDARD,
        "crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("humidity.changed", _CHANGED_THRESHOLD, False, False),
        ("humidity.crossed_threshold", _PERCENT_CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "sensor": [
            *parametrize_numerical_state_value_changed_trigger_states(
                "humidity.changed",
                device_class=SensorDeviceClass.HUMIDITY,
                unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "humidity.crossed_threshold",
                device_class=SensorDeviceClass.HUMIDITY,
                unit_attributes={EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
            ),
        ],
        "climate": [
            *parametrize_numerical_attribute_changed_trigger_states(
                "humidity.changed",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.CURRENT_HUMIDITY,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "humidity.crossed_threshold",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.CURRENT_HUMIDITY,
                attribute_required=True,
            ),
        ],
        "humidifier": [
            *parametrize_numerical_attribute_changed_trigger_states(
                "humidity.changed",
                STATE_ON,
                HumidifierEntityStateAttribute.CURRENT_HUMIDITY,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "humidity.crossed_threshold",
                STATE_ON,
                HumidifierEntityStateAttribute.CURRENT_HUMIDITY,
                attribute_required=True,
            ),
        ],
        "weather": [
            *parametrize_numerical_attribute_changed_trigger_states(
                "humidity.changed",
                "sunny",
                WeatherEntityStateAttribute.HUMIDITY,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "humidity.crossed_threshold",
                "sunny",
                WeatherEntityStateAttribute.HUMIDITY,
                attribute_required=True,
            ),
        ],
    }


@pytest.mark.parametrize(
    ("trigger", "trigger_options", "limit_entities"),
    [
        (
            "humidity.changed",
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.humidity_above"},
                    "value_max": {"entity": "sensor.humidity_below"},
                },
            },
            ["sensor.humidity_above", "sensor.humidity_below"],
        ),
        (
            "humidity.crossed_threshold",
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.humidity_lower"},
                    "value_max": {"entity": "sensor.humidity_upper"},
                },
            },
            ["sensor.humidity_lower", "sensor.humidity_upper"],
        ),
    ],
)
async def test_humidity_trigger_ignores_limit_entity_with_wrong_unit(
    hass: HomeAssistant,
    trigger: str,
    trigger_options: dict[str, Any],
    limit_entities: list[str],
) -> None:
    """Test humidity triggers do not fire if limit entity unit is not %."""
    await assert_trigger_ignores_limit_entities_with_wrong_unit(
        hass,
        trigger=trigger,
        trigger_options=trigger_options,
        entity_id="climate.test_climate",
        reset_state={
            "state": HVACMode.AUTO,
            "attributes": {ClimateEntityStateAttribute.CURRENT_HUMIDITY: 0},
        },
        trigger_state={
            "state": HVACMode.AUTO,
            "attributes": {ClimateEntityStateAttribute.CURRENT_HUMIDITY: 50},
        },
        limit_entities=[
            (limit_entities[0], "10"),
            (limit_entities[1], "90"),
        ],
        correct_unit="%",
        wrong_unit="g/m³",
    )
