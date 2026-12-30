"""Test temperature trigger."""

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    arm_trigger,
    parametrize_numerical_attribute_changed_trigger_states,
    parametrize_numerical_attribute_crossed_threshold_trigger_states,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.climate import (
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    HVACMode,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.temperature.trigger import TRIGGERS
from homeassistant.components.water_heater import (
    WaterHeaterCapabilityAttribute,
    WaterHeaterStateAttribute,
)
from homeassistant.components.weather import (
    WeatherEntityCapabilityAttribute,
    WeatherEntityStateAttribute,
)
from homeassistant.const import EntityStateAttribute, TargetKey, UnitOfTemperature
from homeassistant.core import HomeAssistant

_SENSOR_UNIT_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
}
_CLIMATE_UNIT_ATTRIBUTES = {
    ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
}
_WATER_HEATER_UNIT_ATTRIBUTES = {
    WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
}
_WEATHER_UNIT_ATTRIBUTES = {
    WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
}


_CELSIUS_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {"number": 20, "unit_of_measurement": "\u00b0C"},
    }
}

_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}


class TestTemperatureTriggers(EntityTriggerTests):
    """Test the temperature triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "changed": TargetSupport.STANDARD,
        "crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("temperature.changed", _CHANGED_THRESHOLD, False, False),
        ("temperature.crossed_threshold", _CELSIUS_CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "sensor": [
            *parametrize_numerical_state_value_changed_trigger_states(
                "temperature.changed",
                device_class=SensorDeviceClass.TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_SENSOR_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "temperature.crossed_threshold",
                device_class=SensorDeviceClass.TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_SENSOR_UNIT_ATTRIBUTES,
            ),
        ],
        "climate": [
            *parametrize_numerical_attribute_changed_trigger_states(
                "temperature.changed",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_CLIMATE_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "temperature.crossed_threshold",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_CLIMATE_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
        ],
        "water_heater": [
            *parametrize_numerical_attribute_changed_trigger_states(
                "temperature.changed",
                "eco",
                WaterHeaterStateAttribute.CURRENT_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_WATER_HEATER_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "temperature.crossed_threshold",
                "eco",
                WaterHeaterStateAttribute.CURRENT_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_WATER_HEATER_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
        ],
        "weather": [
            *parametrize_numerical_attribute_changed_trigger_states(
                "temperature.changed",
                "sunny",
                WeatherEntityStateAttribute.TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_WEATHER_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "temperature.crossed_threshold",
                "sunny",
                WeatherEntityStateAttribute.TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_WEATHER_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
        ],
    }


# --- Unit conversion tests ---


async def test_temperature_trigger_unit_conversion_sensor_celsius_to_fahrenheit(
    hass: HomeAssistant,
) -> None:
    """Test trigger converts sensor value from C to F for comparison."""
    calls: list[str] = []
    entity_id = "sensor.test_temp"

    # Sensor reports in °C, trigger configured in °F with threshold above 70°F
    hass.states.async_set(
        entity_id,
        "20",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "temperature.crossed_threshold",
        {
            "threshold": {
                "type": "above",
                "value": {"number": 70, "unit_of_measurement": "°F"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 20°C = 68°F, which is below 70°F - should NOT trigger
    hass.states.async_set(
        entity_id,
        "20",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 22°C = 71.6°F, which is above 70°F - should trigger
    hass.states.async_set(
        entity_id,
        "22",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    calls.clear()


async def test_temperature_trigger_unit_conversion_sensor_fahrenheit_to_celsius(
    hass: HomeAssistant,
) -> None:
    """Test trigger converts sensor value from F to C for comparison."""
    calls: list[str] = []
    entity_id = "sensor.test_temp"

    # Sensor reports in °F, trigger configured in °C with threshold above 25°C
    hass.states.async_set(
        entity_id,
        "70",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "temperature.crossed_threshold",
        {
            "threshold": {
                "type": "above",
                "value": {"number": 25, "unit_of_measurement": "°C"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 70°F = 21.1°C, which is below 25°C - should NOT trigger
    hass.states.async_set(
        entity_id,
        "70",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 80°F = 26.7°C, which is above 25°C - should trigger
    hass.states.async_set(
        entity_id,
        "80",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    calls.clear()


async def test_temperature_trigger_unit_conversion_changed(
    hass: HomeAssistant,
) -> None:
    """Test temperature changed trigger with unit conversion and above/below limits."""
    calls: list[str] = []
    entity_id = "sensor.test_temp"

    # Sensor reports in C, trigger configured in F:
    # above 68F (20C), below 77F (25C)
    hass.states.async_set(
        entity_id,
        "18",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "temperature.changed",
        {
            "threshold": {
                "type": "between",
                "value_min": {"number": 68, "unit_of_measurement": "°F"},
                "value_max": {"number": 77, "unit_of_measurement": "°F"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 18°C = 64.4°F, below 68°F - should NOT trigger
    hass.states.async_set(
        entity_id,
        "19",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 22°C = 71.6°F, between 68°F and 77°F - should trigger
    hass.states.async_set(
        entity_id,
        "22",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    calls.clear()

    # 26°C = 78.8°F, above 77°F - should NOT trigger
    hass.states.async_set(
        entity_id,
        "26",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_temperature_trigger_unit_conversion_weather(
    hass: HomeAssistant,
) -> None:
    """Test temperature trigger with unit conversion for weather entities."""
    calls: list[str] = []
    entity_id = "weather.test"

    # Weather reports in F, trigger configured in C with threshold
    # above 25C
    hass.states.async_set(
        entity_id,
        "sunny",
        {
            WeatherEntityStateAttribute.TEMPERATURE: 70,
            WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "temperature.crossed_threshold",
        {
            "threshold": {
                "type": "above",
                "value": {"number": 25, "unit_of_measurement": "°C"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 70°F = 21.1°C, below 25°C - should NOT trigger
    hass.states.async_set(
        entity_id,
        "sunny",
        {
            WeatherEntityStateAttribute.TEMPERATURE: 70,
            WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 80°F = 26.7°C, above 25°C - should trigger
    hass.states.async_set(
        entity_id,
        "sunny",
        {
            WeatherEntityStateAttribute.TEMPERATURE: 80,
            WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    calls.clear()


@pytest.mark.parametrize(
    ("entity_id", "state", "temperature_attribute", "unit_attribute"),
    [
        pytest.param(
            "climate.test",
            HVACMode.AUTO,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT,
            id="climate",
        ),
        pytest.param(
            "water_heater.test",
            "eco",
            WaterHeaterStateAttribute.CURRENT_TEMPERATURE,
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT,
            id="water_heater",
        ),
    ],
)
async def test_temperature_trigger_unit_conversion_temperature_unit_attribute(
    hass: HomeAssistant,
    entity_id: str,
    state: str,
    temperature_attribute: str,
    unit_attribute: str,
) -> None:
    """Test the trigger uses the temperature_unit attribute, not the system unit."""
    calls: list[str] = []

    # The system unit is °C, the entity reports in °F
    hass.states.async_set(
        entity_id,
        state,
        {
            temperature_attribute: 70,
            unit_attribute: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "temperature.crossed_threshold",
        {
            "threshold": {
                "type": "above",
                "value": {"number": 25, "unit_of_measurement": "°C"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 70°F = 21.1°C, below 25°C - should NOT trigger
    hass.states.async_set(
        entity_id,
        state,
        {
            temperature_attribute: 70,
            unit_attribute: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 80°F = 26.7°C, above 25°C - should trigger
    hass.states.async_set(
        entity_id,
        state,
        {
            temperature_attribute: 80,
            unit_attribute: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
