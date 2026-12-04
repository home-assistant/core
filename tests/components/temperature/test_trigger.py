"""Test temperature trigger."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    TriggerStateDescription,
    arm_trigger,
    assert_trigger_behavior_all,
    assert_trigger_behavior_each,
    assert_trigger_behavior_first,
    assert_trigger_options_supported,
    assert_triggers_target_support,
    parametrize_numerical_attribute_changed_trigger_states,
    parametrize_numerical_attribute_crossed_threshold_trigger_states,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
    parametrize_target_entities,
    target_entities,
)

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


@pytest.fixture
async def target_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple sensor entities associated with different targets."""
    return await target_entities(hass, "sensor")


@pytest.fixture
async def target_climates(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple climate entities associated with different targets."""
    return await target_entities(hass, "climate")


@pytest.fixture
async def target_water_heaters(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple water_heater entities associated with different targets."""
    return await target_entities(hass, "water_heater")


@pytest.fixture
async def target_weathers(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple weather entities associated with different targets."""
    return await target_entities(hass, "weather")


_CELSIUS_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {"number": 20, "unit_of_measurement": "\u00b0C"},
    }
}

_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}


_TRIGGER_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "changed": TargetSupport.STANDARD,
    "crossed_threshold": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("trigger_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("temperature.changed", _CHANGED_THRESHOLD, False, False),
        ("temperature.crossed_threshold", _CELSIUS_CROSSED_THRESHOLD, True, True),
    ],
)
async def test_temperature_trigger_options_validation(
    hass: HomeAssistant,
    trigger_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that temperature triggers support the expected options."""
    await assert_trigger_options_supported(
        hass,
        trigger_key,
        base_options,
        supports_behavior=supports_behavior,
        supports_duration=supports_duration,
    )


def test_trigger_target_support() -> None:
    """Certify the trigger registry matches its declared target support."""
    assert_triggers_target_support(TRIGGERS, _TRIGGER_TARGET_SUPPORT)


# --- Sensor domain tests (value in state.state) ---


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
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
)
async def test_temperature_trigger_sensor_behavior_each(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test trigger fires for sensor entities with device_class temperature."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_state_value_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            device_class=SensorDeviceClass.TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_SENSOR_UNIT_ATTRIBUTES,
        ),
    ],
)
async def test_temperature_trigger_sensor_crossed_threshold_behavior_first(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold trigger fires on first sensor state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_state_value_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            device_class=SensorDeviceClass.TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_SENSOR_UNIT_ATTRIBUTES,
        ),
    ],
)
async def test_temperature_trigger_sensor_crossed_threshold_behavior_all(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold trigger fires when all sensors have changed state."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


# --- Climate domain tests (value in current_temperature attribute) ---


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("climate"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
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
)
async def test_temperature_trigger_climate_behavior_each(
    hass: HomeAssistant,
    target_climates: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test temperature trigger fires for climate entities."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_climates,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("climate"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_attribute_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            HVACMode.AUTO,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_CLIMATE_UNIT_ATTRIBUTES,
            attribute_required=True,
        ),
    ],
)
async def test_temperature_trigger_climate_crossed_threshold_behavior_first(
    hass: HomeAssistant,
    target_climates: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold trigger fires on first climate state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_climates,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("climate"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_attribute_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            HVACMode.AUTO,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_CLIMATE_UNIT_ATTRIBUTES,
            attribute_required=True,
        ),
    ],
)
async def test_temperature_trigger_climate_crossed_threshold_behavior_all(
    hass: HomeAssistant,
    target_climates: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold trigger fires when all climate entities have changed state."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_climates,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


# --- Water heater domain tests (value in current_temperature attribute) ---


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("water_heater"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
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
)
async def test_temperature_trigger_water_heater_behavior_each(
    hass: HomeAssistant,
    target_water_heaters: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test temperature trigger fires for water_heater entities."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_water_heaters,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("water_heater"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_attribute_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            "eco",
            WaterHeaterStateAttribute.CURRENT_TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_WATER_HEATER_UNIT_ATTRIBUTES,
            attribute_required=True,
        ),
    ],
)
async def test_temperature_trigger_water_heater_crossed_threshold_behavior_first(
    hass: HomeAssistant,
    target_water_heaters: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold fires on first water_heater state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_water_heaters,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("water_heater"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_attribute_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            "eco",
            WaterHeaterStateAttribute.CURRENT_TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_WATER_HEATER_UNIT_ATTRIBUTES,
            attribute_required=True,
        ),
    ],
)
async def test_temperature_trigger_water_heater_crossed_threshold_behavior_all(
    hass: HomeAssistant,
    target_water_heaters: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold fires when all water_heater entities have changed state."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_water_heaters,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


# --- Weather domain tests (value in temperature attribute) ---


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("weather"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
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
)
async def test_temperature_trigger_weather_behavior_each(
    hass: HomeAssistant,
    target_weathers: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test temperature trigger fires for weather entities."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_weathers,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("weather"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_attribute_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            "sunny",
            WeatherEntityStateAttribute.TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_WEATHER_UNIT_ATTRIBUTES,
            attribute_required=True,
        ),
    ],
)
async def test_temperature_trigger_weather_crossed_threshold_behavior_first(
    hass: HomeAssistant,
    target_weathers: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold trigger fires on first weather state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_weathers,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("weather"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_numerical_attribute_crossed_threshold_trigger_states(
            "temperature.crossed_threshold",
            "sunny",
            WeatherEntityStateAttribute.TEMPERATURE,
            threshold_unit=UnitOfTemperature.CELSIUS,
            unit_attributes=_WEATHER_UNIT_ATTRIBUTES,
            attribute_required=True,
        ),
    ],
)
async def test_temperature_trigger_weather_crossed_threshold_behavior_all(
    hass: HomeAssistant,
    target_weathers: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test crossed_threshold fires when all weather entities have changed state."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_weathers,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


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
