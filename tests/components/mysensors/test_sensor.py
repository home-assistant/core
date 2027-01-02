"""Provide tests for mysensors sensor platform."""

from collections.abc import Callable

from mysensors.sensor import Sensor
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    LIGHT_LUX,
    PERCENTAGE,
    EntityStateAttribute,
    UnitOfApparentPower,
    UnitOfConductivity,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfLength,
    UnitOfMass,
    UnitOfPower,
    UnitOfReactivePower,
    UnitOfSoundPressure,
    UnitOfTemperature,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)


async def test_gps_sensor(
    hass: HomeAssistant,
    gps_sensor: Sensor,
    receive_message: Callable[[str], None],
) -> None:
    """Test a gps sensor."""
    entity_id = "sensor.gps_sensor_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "40.741894,-73.989311,12"
    assert state.attributes["battery_level"] == 0

    altitude = 0
    new_coords = "40.782,-73.965"
    message_string = f"1;1;1;0;49;{new_coords},{altitude}\n"

    receive_message(message_string)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == f"{new_coords},{altitude}"


async def test_ir_transceiver(
    hass: HomeAssistant,
    ir_transceiver: Sensor,
    receive_message: Callable[[str], None],
) -> None:
    """Test an ir transceiver."""
    entity_id = "sensor.ir_transceiver_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "test_code"
    assert state.attributes["battery_level"] == 0

    receive_message("1;1;1;0;50;new_code\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "new_code"


async def test_battery_entity(
    hass: HomeAssistant,
    battery_sensor: Sensor,
    receive_message: Callable[[str], None],
) -> None:
    """Test sensor with battery level reporting."""
    battery_entity_id = "sensor.battery_sensor_1_battery"
    state = hass.states.get(battery_entity_id)
    assert state
    assert state.state == "42"
    assert "battery_level" not in state.attributes

    receive_message("1;255;3;0;0;84\n")
    await hass.async_block_till_done()

    state = hass.states.get(battery_entity_id)
    assert state
    assert state.state == "84"
    assert "battery_level" not in state.attributes


async def test_power_sensor(
    hass: HomeAssistant,
    power_sensor: Sensor,
    integration: MockConfigEntry,
) -> None:
    """Test a power sensor."""
    entity_id = "sensor.power_sensor_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "1200"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.POWER
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.MEASUREMENT
    )
    assert state.attributes["battery_level"] == 0


async def test_energy_sensor(
    hass: HomeAssistant,
    energy_sensor: Sensor,
    integration: MockConfigEntry,
) -> None:
    """Test an energy sensor."""
    entity_id = "sensor.energy_sensor_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "18000"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENERGY
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfEnergy.KILO_WATT_HOUR
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.TOTAL_INCREASING
    )
    assert state.attributes["battery_level"] == 0


async def test_sound_sensor(
    hass: HomeAssistant,
    sound_sensor: Sensor,
    integration: MockConfigEntry,
) -> None:
    """Test a sound sensor."""
    entity_id = "sensor.sound_sensor_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "10"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.SOUND_PRESSURE
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "dB"
    assert state.attributes["battery_level"] == 0


async def test_distance_sensor(
    hass: HomeAssistant,
    distance_sensor: Sensor,
    integration: MockConfigEntry,
) -> None:
    """Test a distance sensor."""
    entity_id = "sensor.distance_sensor_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "15"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DISTANCE
    )
    assert EntityStateAttribute.ICON not in state.attributes
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "cm"
    assert state.attributes["battery_level"] == 0


@pytest.mark.parametrize(
    ("unit_system", "unit"),
    [
        (METRIC_SYSTEM, UnitOfTemperature.CELSIUS),
        (US_CUSTOMARY_SYSTEM, UnitOfTemperature.FAHRENHEIT),
    ],
)
async def test_temperature_sensor(
    hass: HomeAssistant,
    temperature_sensor: Sensor,
    receive_message: Callable[[str], None],
    unit_system: UnitSystem,
    unit: str,
) -> None:
    """Test a temperature sensor."""
    entity_id = "sensor.temperature_sensor_1_1"
    hass.config.units = unit_system
    temperature = "22.0"
    message_string = f"1;1;1;0;0;{temperature}\n"

    receive_message(message_string)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == temperature
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == unit
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.MEASUREMENT
    )
    assert state.attributes["battery_level"] == 0


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    ("child_type", "value_type", "unit", "device_class", "state_class", "icon"),
    [
        pytest.param(
            6,
            0,
            UnitOfTemperature.CELSIUS,
            SensorDeviceClass.TEMPERATURE,
            SensorStateClass.MEASUREMENT,
            None,
            id="S_TEMP-V_TEMP",
        ),
        pytest.param(
            7,
            1,
            PERCENTAGE,
            SensorDeviceClass.HUMIDITY,
            SensorStateClass.MEASUREMENT,
            None,
            id="S_HUM-V_HUM",
        ),
        pytest.param(8, 4, None, None, None, "mdi:gauge", id="S_BARO-V_PRESSURE"),
        pytest.param(
            8, 5, None, None, None, "mdi:weather-partly-cloudy", id="S_BARO-V_FORECAST"
        ),
        pytest.param(9, 8, None, None, None, "mdi:weather-windy", id="S_WIND-V_WIND"),
        pytest.param(9, 9, None, None, None, "mdi:weather-windy", id="S_WIND-V_GUST"),
        pytest.param(
            9,
            10,
            DEGREE,
            SensorDeviceClass.WIND_DIRECTION,
            SensorStateClass.MEASUREMENT_ANGLE,
            "mdi:compass",
            id="S_WIND-V_DIRECTION",
        ),
        pytest.param(10, 6, None, None, None, "mdi:weather-rainy", id="S_RAIN-V_RAIN"),
        pytest.param(
            10, 7, None, None, None, "mdi:weather-rainy", id="S_RAIN-V_RAINRATE"
        ),
        pytest.param(11, 11, None, None, None, None, id="S_UV-V_UV"),
        pytest.param(
            12,
            12,
            UnitOfMass.KILOGRAMS,
            SensorDeviceClass.WEIGHT,
            None,
            None,
            id="S_WEIGHT-V_WEIGHT",
        ),
        pytest.param(12, 14, "ohm", None, None, None, id="S_WEIGHT-V_IMPEDANCE"),
        pytest.param(
            13,
            17,
            UnitOfPower.WATT,
            SensorDeviceClass.POWER,
            SensorStateClass.MEASUREMENT,
            None,
            id="S_POWER-V_WATT",
        ),
        pytest.param(
            13,
            18,
            UnitOfEnergy.KILO_WATT_HOUR,
            SensorDeviceClass.ENERGY,
            SensorStateClass.TOTAL_INCREASING,
            None,
            id="S_POWER-V_KWH",
        ),
        pytest.param(
            13,
            54,
            UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
            None,
            None,
            None,
            id="S_POWER-V_VAR",
        ),
        pytest.param(
            13,
            55,
            UnitOfApparentPower.VOLT_AMPERE,
            SensorDeviceClass.APPARENT_POWER,
            None,
            None,
            id="S_POWER-V_VA",
        ),
        pytest.param(
            15,
            13,
            UnitOfLength.METERS,
            SensorDeviceClass.DISTANCE,
            None,
            None,
            id="S_DISTANCE-V_DISTANCE",
        ),
        pytest.param(
            16,
            23,
            PERCENTAGE,
            None,
            None,
            "mdi:white-balance-sunny",
            id="S_LIGHT_LEVEL-V_LIGHT_LEVEL",
        ),
        pytest.param(
            16,
            37,
            LIGHT_LUX,
            SensorDeviceClass.ILLUMINANCE,
            SensorStateClass.MEASUREMENT,
            None,
            id="S_LIGHT_LEVEL-V_LEVEL",
        ),
        pytest.param(20, 50, None, None, None, "mdi:remote", id="S_IR-V_IR_RECORD"),
        pytest.param(
            21, 34, UnitOfLength.METERS, None, None, "mdi:gauge", id="S_WATER-V_FLOW"
        ),
        pytest.param(
            21,
            35,
            UnitOfVolume.CUBIC_METERS,
            SensorDeviceClass.VOLUME,
            None,
            None,
            id="S_WATER-V_VOLUME",
        ),
        pytest.param(24, 37, None, None, None, None, id="S_DUST-V_LEVEL"),
        pytest.param(
            30,
            38,
            UnitOfElectricPotential.VOLT,
            SensorDeviceClass.VOLTAGE,
            SensorStateClass.MEASUREMENT,
            None,
            id="S_MULTIMETER-V_VOLTAGE",
        ),
        pytest.param(
            30,
            39,
            UnitOfElectricCurrent.AMPERE,
            SensorDeviceClass.CURRENT,
            SensorStateClass.MEASUREMENT,
            None,
            id="S_MULTIMETER-V_CURRENT",
        ),
        pytest.param(
            33,
            37,
            UnitOfSoundPressure.DECIBEL,
            SensorDeviceClass.SOUND_PRESSURE,
            None,
            None,
            id="S_SOUND-V_LEVEL",
        ),
        pytest.param(
            34, 37, UnitOfFrequency.HERTZ, None, None, None, id="S_VIBRATION-V_LEVEL"
        ),
        pytest.param(
            35, 37, PERCENTAGE, None, None, "mdi:water-percent", id="S_MOISTURE-V_LEVEL"
        ),
        pytest.param(
            39, 51, None, SensorDeviceClass.PH, None, None, id="S_WATER_QUALITY-V_PH"
        ),
        pytest.param(
            39,
            52,
            UnitOfElectricPotential.MILLIVOLT,
            SensorDeviceClass.VOLTAGE,
            None,
            None,
            id="S_WATER_QUALITY-V_ORP",
        ),
        pytest.param(
            39,
            53,
            UnitOfConductivity.MICROSIEMENS_PER_CM,
            None,
            None,
            None,
            id="S_WATER_QUALITY-V_EC",
        ),
    ],
)
async def test_sensor_attributes(
    hass: HomeAssistant,
    receive_message: Callable[[str], None],
    child_type: int,
    value_type: int,
    unit: str | None,
    device_class: SensorDeviceClass | None,
    state_class: SensorStateClass | None,
    icon: str | None,
) -> None:
    """Test the attributes of the sensor of a child type and value type."""
    receive_message("1;255;0;0;17;2.3.2\n")
    receive_message("1;255;3;0;11;Test Sketch\n")
    receive_message(f"1;1;0;0;{child_type};\n")
    receive_message(f"1;1;1;0;{value_type};{'sunny' if value_type == 5 else '12'}\n")
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sketch_1_1")

    assert state
    attributes = state.attributes
    assert attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == unit
    assert attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class
    assert attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS) == state_class
    assert attributes.get(EntityStateAttribute.ICON) == icon
