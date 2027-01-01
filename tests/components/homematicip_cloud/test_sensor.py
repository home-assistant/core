"""Tests for HomematicIP Cloud sensor."""

from typing import Any
from unittest.mock import patch

from homematicip.base.enums import UserRole, ValveState, WindowState
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homematicip_cloud import DOMAIN
from homeassistant.components.homematicip_cloud.const import (
    HMIPC_AUTHTOKEN,
    HMIPC_CLIENT_ID,
    HMIPC_HAPID,
    HMIPC_NAME,
)
from homeassistant.components.homematicip_cloud.entity import (
    ATTR_CONFIG_PENDING,
    ATTR_DEVICE_OVERHEATED,
    ATTR_DEVICE_OVERLOADED,
    ATTR_DEVICE_UNTERVOLTAGE,
    ATTR_DUTY_CYCLE_REACHED,
    ATTR_RSSI_DEVICE,
    ATTR_RSSI_PEER,
)
from homeassistant.components.homematicip_cloud.hap import HomematicipHAP
from homeassistant.components.homematicip_cloud.sensor import (
    ATTR_ACCELERATION_SENSOR_NEUTRAL_POSITION,
    ATTR_ACCELERATION_SENSOR_SECOND_TRIGGER_ANGLE,
    ATTR_ACCELERATION_SENSOR_TRIGGER_ANGLE,
    ATTR_CURRENT_ILLUMINATION,
    ATTR_HIGHEST_ILLUMINATION,
    ATTR_LEFT_COUNTER,
    ATTR_LOWEST_ILLUMINATION,
    ATTR_RIGHT_COUNTER,
    ATTR_TEMPERATURE_OFFSET,
    ATTR_WIND_DIRECTION,
    ATTR_WIND_DIRECTION_VARIATION,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    UnitOfLength,
    UnitOfPower,
    UnitOfRatio,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .helper import (
    AUTH_TOKEN,
    HomeFactory,
    async_manipulate_test_data,
    get_and_check_entity_basics,
)


async def test_hmip_accesspoint_status(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipSwitch."""
    entity_id = "sensor.home_control_access_point_duty_cycle"
    entity_name = "HOME_CONTROL_ACCESS_POINT Duty cycle"
    device_model = "HmIP-HAP"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["HOME_CONTROL_ACCESS_POINT"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )
    assert hmip_device
    assert ha_state.state == "8.0"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert ha_state.attributes["icon"] == "mdi:access-point-network"


async def test_hmip_heating_thermostat(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipHeatingThermostat."""
    entity_id = "sensor.heizkorperthermostat_heating"
    entity_name = "Heizkörperthermostat Heating"
    device_model = "HMIP-eTRV"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Heizkörperthermostat"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "0"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    await async_manipulate_test_data(hass, hmip_device, "valvePosition", 0.37)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "37"

    await async_manipulate_test_data(hass, hmip_device, "valveState", "nn")
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN

    await async_manipulate_test_data(
        hass, hmip_device, "valveState", ValveState.ADAPTION_DONE
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "37"

    await async_manipulate_test_data(hass, hmip_device, "lowBat", True)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes["icon"] == "mdi:battery-outline"


async def test_hmip_humidity_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipHumiditySensor."""
    entity_id = "sensor.bwth_1_humidity"
    entity_name = "BWTH 1 Humidity"
    device_model = "HmIP-BWTH"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["BWTH 1"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "40"
    assert ha_state.attributes["unit_of_measurement"] == PERCENTAGE
    await async_manipulate_test_data(hass, hmip_device, "humidity", 45)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "45"
    # test common attributes
    assert ha_state.attributes[ATTR_RSSI_DEVICE] == -76
    assert ha_state.attributes[ATTR_RSSI_PEER] == -77


async def test_hmip_temperature_sensor1(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureSensor."""
    entity_id = "sensor.bwth_1_temperature"
    entity_name = "BWTH 1 Temperature"
    device_model = "HmIP-BWTH"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["BWTH 1"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "21.0"
    assert ha_state.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS
    await async_manipulate_test_data(hass, hmip_device, "actualTemperature", 23.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.5"

    assert not ha_state.attributes.get("temperature_offset")
    await async_manipulate_test_data(hass, hmip_device, "temperatureOffset", 10)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[ATTR_TEMPERATURE_OFFSET] == 10


async def test_hmip_temperature_sensor2(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureSensor."""
    entity_id = "sensor.heizkorperthermostat_temperature"
    entity_name = "Heizkörperthermostat Temperature"
    device_model = "HMIP-eTRV"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Heizkörperthermostat"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "20.0"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    await async_manipulate_test_data(hass, hmip_device, "valveActualTemperature", 23.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.5"

    assert not ha_state.attributes.get(ATTR_TEMPERATURE_OFFSET)
    await async_manipulate_test_data(hass, hmip_device, "temperatureOffset", 10)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[ATTR_TEMPERATURE_OFFSET] == 10


async def test_hmip_temperature_sensor3(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureSensor."""
    entity_id = "sensor.raumbediengerat_analog_temperature"
    entity_name = "Raumbediengerät Analog Temperature"
    device_model = "ALPHA-IP-RBGa"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Raumbediengerät Analog"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "23.3"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    await async_manipulate_test_data(hass, hmip_device, "actualTemperature", 23.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.5"

    assert not ha_state.attributes.get(ATTR_TEMPERATURE_OFFSET)
    await async_manipulate_test_data(hass, hmip_device, "temperatureOffset", 10)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[ATTR_TEMPERATURE_OFFSET] == 10


async def test_hmip_thermostat_evo_heating(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipHeatingThermostat for HmIP-eTRV-E."""
    entity_id = "sensor.thermostat_evo_heating"
    entity_name = "thermostat_evo Heating"
    device_model = "HmIP-eTRV-E"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["thermostat_evo"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "33"
    await async_manipulate_test_data(hass, hmip_device, "valvePosition", 0.4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert ha_state.state == "40"


async def test_hmip_thermostat_evo_temperature(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureSensor."""
    entity_id = "sensor.thermostat_evo_temperature"
    entity_name = "thermostat_evo Temperature"
    device_model = "HmIP-eTRV-E"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["thermostat_evo"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "18.7"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    await async_manipulate_test_data(hass, hmip_device, "valveActualTemperature", 23.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.5"

    await async_manipulate_test_data(hass, hmip_device, "temperatureOffset", 0.7)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[ATTR_TEMPERATURE_OFFSET] == 0.7


async def test_hmip_power_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipPowerSensor."""
    entity_id = "sensor.flur_oben_power"
    entity_name = "Flur oben Power"
    device_model = "HmIP-BSM"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Flur oben"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "0.0"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfPower.WATT
    )
    await async_manipulate_test_data(hass, hmip_device, "currentPowerConsumption", 23.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.5"
    # test common attributes
    assert not ha_state.attributes.get(ATTR_DEVICE_OVERHEATED)
    assert not ha_state.attributes.get(ATTR_DEVICE_OVERLOADED)
    assert not ha_state.attributes.get(ATTR_DEVICE_UNTERVOLTAGE)
    assert not ha_state.attributes.get(ATTR_DUTY_CYCLE_REACHED)
    assert not ha_state.attributes.get(ATTR_CONFIG_PENDING)
    await async_manipulate_test_data(hass, hmip_device, "deviceOverheated", True)
    await async_manipulate_test_data(hass, hmip_device, "deviceOverloaded", True)
    await async_manipulate_test_data(hass, hmip_device, "deviceUndervoltage", True)
    await async_manipulate_test_data(hass, hmip_device, "dutyCycle", True)
    await async_manipulate_test_data(hass, hmip_device, "configPending", True)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[ATTR_DEVICE_OVERHEATED]
    assert ha_state.attributes[ATTR_DEVICE_OVERLOADED]
    assert ha_state.attributes[ATTR_DEVICE_UNTERVOLTAGE]
    assert ha_state.attributes[ATTR_DUTY_CYCLE_REACHED]
    assert ha_state.attributes[ATTR_CONFIG_PENDING]


async def test_hmip_power_and_energy_without_device_class(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the power and energy of a device the library has no class for."""
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.SENSOR],
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["Deckenlicht"], test_groups=[]
        )

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    entity_id = "sensor.deckenlicht_power"
    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    await async_manipulate_test_data(
        hass,
        hmip_device,
        "currentPowerConsumption",
        23.5,
        channel=0,
        channel_real_index=1,
    )
    assert hass.states.get(entity_id).state == "23.5"


async def test_hmip_illuminance_sensor1(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipIlluminanceSensor."""
    entity_id = "sensor.wettersensor_illuminance"
    entity_name = "Wettersensor Illuminance"
    device_model = "HmIP-SWO-B"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wettersensor"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "4890.0"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == LIGHT_LUX
    await async_manipulate_test_data(hass, hmip_device, "illumination", 231)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "231"


async def test_hmip_illuminance_sensor2(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipIlluminanceSensor."""
    entity_id = "sensor.lichtsensor_nord_illuminance"
    entity_name = "Lichtsensor Nord Illuminance"
    device_model = "HmIP-SLO"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Lichtsensor Nord"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "807.3"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == LIGHT_LUX
    await async_manipulate_test_data(hass, hmip_device, "averageIllumination", 231)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "231"
    assert ha_state.attributes[ATTR_CURRENT_ILLUMINATION] == 785.2
    assert ha_state.attributes[ATTR_HIGHEST_ILLUMINATION] == 837.1
    assert ha_state.attributes[ATTR_LOWEST_ILLUMINATION] == 785.2


async def test_hmip_motion_detector_push_button_single_illuminance(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test MotionDetectorPushButton produces exactly one illuminance sensor."""
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Bewegungsmelder für 55er Rahmen – innen"]
    )
    illuminance_states = [
        state
        for state in hass.states.async_all("sensor")
        if state.entity_id.endswith("_illuminance")
    ]
    assert len(illuminance_states) == 1
    assert (
        illuminance_states[0].entity_id
        == "sensor.bewegungsmelder_fur_55er_rahmen_innen_illuminance"
    )
    assert illuminance_states[0].state == "14.2"
    assert "does not generate unique IDs" not in caplog.text


async def test_hmip_motion_detector_switch_outdoor_illuminance(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the illuminance of a motion detector with switching actuator."""
    entity_id = "sensor.bewegungsmelder_haustur_illuminance"
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.SENSOR],
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["Bewegungsmelder Haustür"], test_groups=[]
        )

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    await async_manipulate_test_data(
        hass, hmip_device, "illumination", 231, channel=0, channel_real_index=1
    )
    assert hass.states.get(entity_id).state == "231"


async def test_hmip_windspeed_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipWindspeedSensor."""
    entity_id = "sensor.wettersensor_pro_wind_speed"
    entity_name = "Wettersensor - pro Wind speed"
    device_model = "HmIP-SWO-PR"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wettersensor - pro"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "2.6"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfSpeed.KILOMETERS_PER_HOUR
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    await async_manipulate_test_data(hass, hmip_device, "windSpeed", 9.4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "9.4"

    assert ha_state.attributes[ATTR_WIND_DIRECTION_VARIATION] == 56.25
    assert ha_state.attributes[ATTR_WIND_DIRECTION] == "WNW"

    wind_directions = {
        25: "NNE",
        37.5: "NE",
        70: "ENE",
        92.5: "E",
        115: "ESE",
        137.5: "SE",
        160: "SSE",
        182.5: "S",
        205: "SSW",
        227.5: "SW",
        250: "WSW",
        272.5: UnitOfPower.WATT,
        295: "WNW",
        317.5: "NW",
        340: "NNW",
        0: "N",
    }

    for direction, txt in wind_directions.items():
        await async_manipulate_test_data(hass, hmip_device, "windDirection", direction)
        ha_state = hass.states.get(entity_id)
        assert ha_state.attributes[ATTR_WIND_DIRECTION] == txt


async def test_hmip_today_rain_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTodayRainSensor."""
    entity_id = "sensor.weather_sensor_plus_today_rain"
    entity_name = "Weather Sensor – plus Today rain"
    device_model = "HmIP-SWO-PL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Weather Sensor – plus"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "3.9"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.MILLIMETERS
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    await async_manipulate_test_data(hass, hmip_device, "todayRainCounter", 14.2)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "14.2"


async def test_hmip_temperature_external_sensor_channel_1(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureDifferenceSensor Channel 1 HmIP-STE2-PCB."""
    entity_id = "sensor.ste2_channel_1_temperature"
    entity_name = "STE2 Channel 1 temperature"
    device_model = "HmIP-STE2-PCB"

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_devices=["STE2"])
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    hmip_device = mock_hap.hmip_device_by_entity_id.get(entity_id)

    await async_manipulate_test_data(hass, hmip_device, "temperatureExternalOne", 25.4)

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "25.4"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    await async_manipulate_test_data(hass, hmip_device, "temperatureExternalOne", 23.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.5"


async def test_hmip_temperature_external_sensor_channel_2(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureDifferenceSensor Channel 2 HmIP-STE2-PCB."""
    entity_id = "sensor.ste2_channel_2_temperature"
    entity_name = "STE2 Channel 2 temperature"
    device_model = "HmIP-STE2-PCB"

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_devices=["STE2"])
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    hmip_device = mock_hap.hmip_device_by_entity_id.get(entity_id)

    await async_manipulate_test_data(hass, hmip_device, "temperatureExternalTwo", 22.4)

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "22.4"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    await async_manipulate_test_data(hass, hmip_device, "temperatureExternalTwo", 23.4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "23.4"


async def test_hmip_temperature_external_sensor_delta(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTemperatureDifferenceSensor Delta HmIP-STE2-PCB."""
    entity_id = "sensor.ste2_delta_temperature"
    entity_name = "STE2 Delta temperature"
    device_model = "HmIP-STE2-PCB"

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_devices=["STE2"])
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    hmip_device = mock_hap.hmip_device_by_entity_id.get(entity_id)

    await async_manipulate_test_data(hass, hmip_device, "temperatureExternalDelta", 0.4)

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "0.4"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    await async_manipulate_test_data(
        hass, hmip_device, "temperatureExternalDelta", -0.5
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "-0.5"


async def test_hmip_passage_detector_delta_counter(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipPassageDetectorDeltaCounter."""
    entity_id = "sensor.spdr_1"
    entity_name = "SPDR_1"
    device_model = "HmIP-SPDR"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "164"
    assert ha_state.attributes[ATTR_LEFT_COUNTER] == 966
    assert ha_state.attributes[ATTR_RIGHT_COUNTER] == 802
    await async_manipulate_test_data(hass, hmip_device, "leftRightCounterDelta", 190)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "190"


async def test_hmip_floor_terminal_block_mechanic_channel_1_valve_position(
    hass: HomeAssistant, default_mock_hap_factory: HomematicipHAP
) -> None:
    """Test FloorTerminalBlockMechanicChannelValve Ch 1 FALMOT-C12."""
    entity_id = "sensor.fussbodenheizungsaktor_heizkreislauf_1_og_bad_r"
    entity_name = "Fußbodenheizungsaktor Heizkreislauf (1) OG Bad r"
    device_model = "HmIP-FALMOT-C12"

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Fu\u00dfbodenheizungsaktor"]
    )
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    hmip_device = mock_hap.hmip_device_by_entity_id.get(entity_id)

    assert ha_state.state == "48"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    await async_manipulate_test_data(hass, hmip_device, "valvePosition", 0.36)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "36"

    await async_manipulate_test_data(hass, hmip_device, "configPending", True)
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes["icon"] == "mdi:alert-circle"

    await async_manipulate_test_data(hass, hmip_device, "configPending", False)
    await async_manipulate_test_data(
        hass, hmip_device, "valveState", ValveState.ADAPTION_IN_PROGRESS
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes["icon"] == "mdi:alert"

    await async_manipulate_test_data(
        hass, hmip_device, "valveState", ValveState.ADAPTION_DONE
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes["icon"] == "mdi:heating-coil"


async def test_hmip_floor_terminal_block_mechanic_channel_valve_state(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test FloorTerminalBlockMechanicChannelValveState."""
    entity_id = "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_1_og_bad_r"
    entity_id_ch10 = (
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_10_og_az_rechts"
    )
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Fußbodenheizungsaktor"]
    )

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "adaption_done"
    assert (
        ha_state.attributes["friendly_name"]
        == "Fußbodenheizungsaktor Valve state Heizkreislauf (1) OG Bad r"
    )
    assert hass.states.get(entity_id_ch10).state == "adaption_done"

    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]

    await async_manipulate_test_data(
        hass,
        hmip_device,
        "valveState",
        ValveState.ADAPTION_IN_PROGRESS,
        channel=10,
        channel_real_index=10,
    )
    assert hass.states.get(entity_id).state == "adaption_done"
    assert hass.states.get(entity_id_ch10).state == "adaption_in_progress"

    await async_manipulate_test_data(
        hass,
        hmip_device,
        "valveState",
        ValveState.ERROR_POSITION,
        channel=10,
        channel_real_index=10,
    )
    assert hass.states.get(entity_id_ch10).state == "error_position"


async def test_hmip_floor_terminal_block_valve_names_match_their_channel(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test each valve sensor carries the label of its own channel.

    The channels are listed as 0, 1, 10, 11, 12, 2, ..., so a lookup by list
    position would put the label of channel 10 on the sensor of channel 2.
    """
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Fußbodenheizungsaktor"]
    )
    device = next(
        device
        for device in mock_hap.home.devices
        if device.id == "3014F7110000000000000049"
    )
    labels = {channel.index: channel.label for channel in device.functionalChannels}

    entries = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_hap.config_entry.entry_id
        )
        if entry.unique_id.startswith("3014F7110000000000000049_")
        and entry.unique_id.endswith("_ftb_valve_position")
    ]
    assert len(entries) == 12
    for entry in entries:
        index = int(entry.unique_id.split("_")[1])
        name = hass.states.get(entry.entity_id).name
        assert name == f"Fußbodenheizungsaktor {labels[index]}"


async def test_hmip_floor_terminal_block_thermal_valve_position(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the valve positions of a floor terminal block with thermal actuators."""
    fixture = await async_load_json_object_fixture(
        hass, "homematicip_cloud.json", DOMAIN
    )
    # the fixture's floor terminal blocks share a label, give this one its own
    device = fixture["devices"]["3014F7110000000000BBBBB1"]
    device["label"] = "FAL230"
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.SENSOR],
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["FAL230"], test_groups=[], extra_devices=[device]
        )

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    entity_id = next(
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_hap.config_entry.entry_id
        )
        if entry.unique_id == "3014F7110000000000BBBBB1_2_ftb_valve_position"
    )
    assert hass.states.get(entity_id).state == "100"
    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    await async_manipulate_test_data(
        hass, hmip_device, "valvePosition", 0.0, channel=0, channel_real_index=2
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "0"
    # no valveState on these channels, so no adaption warning either
    assert ha_state.attributes["icon"] == "mdi:heating-coil"

    await async_manipulate_test_data(
        hass, hmip_device, "valvePosition", None, channel=0, channel_real_index=2
    )
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


async def test_hmip_esi_iec_current_power_consumption(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC currentPowerConsumption Sensor."""
    entity_id = "sensor.esi_iec_currentPowerConsumption"
    entity_name = "esi_iec CurrentPowerConsumption"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_iec"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "432"


async def test_hmip_esi_iec_energy_counter_usage_high_tariff(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC ENERGY_COUNTER_USAGE_HIGH_TARIFF."""
    entity_id = "sensor.esi_iec_energy_counter_usage_high_tariff"
    entity_name = "esi_iec ENERGY_COUNTER_USAGE_HIGH_TARIFF"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_iec"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "194.0"


async def test_hmip_esi_iec_energy_counter_usage_low_tariff(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC ENERGY_COUNTER_USAGE_LOW_TARIFF."""
    entity_id = "sensor.esi_iec_energy_counter_usage_low_tariff"
    entity_name = "esi_iec ENERGY_COUNTER_USAGE_LOW_TARIFF"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_iec"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "0.0"


async def test_hmip_esi_iec_energy_counter_input_single_tariff(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC ENERGY_COUNTER_INPUT_SINGLE_TARIFF."""
    entity_id = "sensor.esi_iec_energy_counter_input_single_tariff"
    entity_name = "esi_iec ENERGY_COUNTER_INPUT_SINGLE_TARIFF"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_iec"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "3.0"


async def test_hmip_esi_iec_unknown_channel(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test devices are loaded partially."""
    not_existing_entity_id = "sensor.esi_iec2_energy_counter_input_single_tariff"
    existing_entity_id = "sensor.esi_iec2_energy_counter_usage_high_tariff"
    await default_mock_hap_factory.async_get_mock_hap(test_devices=["esi_iec2"])

    not_existing_ha_state = hass.states.get(not_existing_entity_id)
    existing_ha_state = hass.states.get(existing_entity_id)

    assert not_existing_ha_state is None
    assert existing_ha_state.state == "194.0"


async def test_hmip_esi_gas_current_gas_flow(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    default_mock_hap_factory: HomeFactory,
) -> None:
    """Test ESI-IEC CurrentGasFlow."""
    entity_id = "sensor.esi_gas_currentgasflow"
    entity_name = "esi_gas CurrentGasFlow"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_gas"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "1.03"
    entry = entity_registry.async_get(entity_id)
    assert entry.options["sensor"]["suggested_display_precision"] == 2


async def test_hmip_esi_inductive(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the gas and water meter readings of the HmIP-ESI-I."""
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.SENSOR],
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["esi_i_gas", "esi_i_water"], test_groups=[]
        )

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    entity_id = "sensor.esi_i_gas_gas_volume"
    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    await async_manipulate_test_data(hass, hmip_device, "gasVolume", 20337.5, channel=1)
    assert hass.states.get(entity_id).state == "20337.5"


async def test_hmip_esi_gas_gas_volume(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC GasVolume."""
    entity_id = "sensor.esi_gas_gasvolume"
    entity_name = "esi_gas GasVolume"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_gas"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "1019.26"


async def test_hmip_esi_led_current_power_consumption(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC currentPowerConsumption Sensor."""
    entity_id = "sensor.esi_led_currentPowerConsumption"
    entity_name = "esi_led CurrentPowerConsumption"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_led"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "189.15"


async def test_hmip_esi_led_energy_counter_usage_high_tariff(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test ESI-IEC ENERGY_COUNTER_USAGE_HIGH_TARIFF."""
    entity_id = "sensor.esi_led_energy_counter_usage_high_tariff"
    entity_name = "esi_led ENERGY_COUNTER_USAGE_HIGH_TARIFF"
    device_model = "HmIP-ESI"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["esi_led"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "23825.748"


async def test_hmip_tilt_vibration_sensor_tilt_state(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTiltVibrationSensor."""
    entity_id = "sensor.neigungssensor_tor_tilt_state"
    entity_name = "Neigungssensor Tor Tilt State"
    device_model = "ELV-SH-CTV"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Neigungssensor Tor"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "neutral"

    await async_manipulate_test_data(hass, hmip_device, "tiltState", "NON_NEUTRAL", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "non_neutral"

    await async_manipulate_test_data(hass, hmip_device, "tiltState", "TILTED", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "tilted"

    assert ha_state.attributes[ATTR_ACCELERATION_SENSOR_NEUTRAL_POSITION] == "VERTICAL"
    assert ha_state.attributes[ATTR_ACCELERATION_SENSOR_TRIGGER_ANGLE] == 20
    assert ha_state.attributes[ATTR_ACCELERATION_SENSOR_SECOND_TRIGGER_ANGLE] == 75


async def test_hmip_rotary_handle_window_state_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipWindowStateSensor exposes the three-way state of HmIP-SRH."""
    entity_id = "sensor.fenstergriffsensor_window_state"
    entity_name = "Fenstergriffsensor Window state"
    device_model = "HmIP-SRH"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Fenstergriffsensor"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "tilted"

    await async_manipulate_test_data(hass, hmip_device, "windowState", WindowState.OPEN)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "open"

    await async_manipulate_test_data(
        hass, hmip_device, "windowState", WindowState.CLOSED
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "closed"

    await async_manipulate_test_data(hass, hmip_device, "windowState", None)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_tilt_vibration_sensor_tilt_angle(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipTiltVibrationSensor."""
    entity_id = "sensor.neigungssensor_tor_tilt_angle"
    entity_name = "Neigungssensor Tor Tilt angle"
    device_model = "ELV-SH-CTV"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Neigungssensor Tor"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "89"


async def test_hmip_temperature_tilt_vibration_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test the ELV-SH-TACO, whose tilt channel sits at index 2, not 1."""
    device_model = "ELV-SH-TACO"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wassertemperatursensor"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass,
        mock_hap,
        "sensor.wassertemperatursensor_tilt_state",
        "Wassertemperatursensor Tilt State",
        device_model,
    )
    assert ha_state.state == "non_neutral"

    await async_manipulate_test_data(hass, hmip_device, "tiltState", "TILTED", 2)
    ha_state = hass.states.get("sensor.wassertemperatursensor_tilt_state")
    assert ha_state.state == "tilted"

    ha_state, _ = get_and_check_entity_basics(
        hass,
        mock_hap,
        "sensor.wassertemperatursensor_tilt_angle",
        "Wassertemperatursensor Tilt angle",
        device_model,
    )
    assert ha_state.state == "92"

    ha_state, _ = get_and_check_entity_basics(
        hass,
        mock_hap,
        "sensor.wassertemperatursensor_temperature",
        "Wassertemperatursensor Temperature",
        device_model,
    )
    assert ha_state.state == "22.9"


async def test_hmip_absolute_humidity_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test absolute humidity sensor (vaporAmount)."""
    entity_id = "sensor.elvshctv_absolute_humidity"
    entity_name = "elvshctv Absolute humidity"
    device_model = "ELV-SH-CTH"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["elvshctv"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "6098.93825139002"


async def test_hmip_absolute_humidity_sensor_invalid_value(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test absolute humidity sensor with invalid value for vaporAmount."""
    entity_id = "sensor.elvshctv_absolute_humidity"
    entity_name = "elvshctv Absolute humidity"
    device_model = "ELV-SH-CTH"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["elvshctv"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    await async_manipulate_test_data(hass, hmip_device, "vaporAmount", None, 1)
    ha_state = hass.states.get(entity_id)

    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_water_valve_current_water_flow(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCurrentWaterFlow."""
    entity_id = "sensor.bewaesserungsaktor_currentwaterflow"
    entity_name = "Bewaesserungsaktor CurrentWaterFlow"
    device_model = "ELV-SH-WSM"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Bewaesserungsaktor"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "12.0"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfVolumeFlowRate.LITERS_PER_MINUTE
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


async def test_hmip_water_supply_stop_water_flow(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the water flow of a water supply stop."""
    entity_id = "sensor.wasserstopp_water_flow"
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.SENSOR],
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["Wasserstopp"], test_groups=[]
        )

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    await async_manipulate_test_data(hass, hmip_device, "waterFlow", 11.55)
    assert hass.states.get(entity_id).state == "11.55"


async def test_hmip_water_valve_water_volume(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipWaterVolume."""
    entity_id = "sensor.bewaesserungsaktor_watervolume"
    entity_name = "Bewaesserungsaktor WaterVolume"
    device_model = "ELV-SH-WSM"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Bewaesserungsaktor"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "455.0"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfVolume.LITERS
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )


async def test_hmip_water_valve_water_volume_since_open(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipWaterVolumeSinceOpen."""
    entity_id = "sensor.bewaesserungsaktor_watervolumesinceopen"
    entity_name = "Bewaesserungsaktor WaterVolumeSinceOpen"
    device_model = "ELV-SH-WSM"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Bewaesserungsaktor"]
    )

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "67.0"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfVolume.LITERS
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )


async def test_hmip_smoke_detector_dirt_level(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    default_mock_hap_factory: HomeFactory,
) -> None:
    """Test HomematicipSmokeDetectorDirtLevel."""
    entity_id = "sensor.rauchwarnmelder_dirt_level"
    entity_name = "Rauchwarnmelder Dirt level"
    device_model = "HmIP-SWSD"

    # Pre-register the entity as enabled before platform loads
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "3014F7110000000000000018_dirt_level",
        suggested_object_id="rauchwarnmelder_dirt_level",
        disabled_by=None,
    )

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Rauchwarnmelder"]
    )

    # Need to wait for entity to be added after enabling
    await hass.async_block_till_done()

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "15.0"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    await async_manipulate_test_data(hass, hmip_device, "dirtLevel", 0.25)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "25.0"


async def test_hmip_smoke_detector_alarm_counter(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test HomematicipSmokeDetectorAlarmCounter."""
    entity_id = "sensor.rauchwarnmelder_smoke_alarm_counter"
    entity_name = "Rauchwarnmelder Alarm counter"
    device_model = "HmIP-SWSD"

    # Pre-register the entity as enabled before platform loads
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "3014F7110000000000000018_smoke_alarm_counter",
        suggested_object_id="rauchwarnmelder_smoke_alarm_counter",
        disabled_by=None,
    )

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Rauchwarnmelder"]
    )

    await hass.async_block_till_done()

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "2"
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )

    await async_manipulate_test_data(hass, hmip_device, "smokeAlarmCounter", 3)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "3"


async def test_hmip_smoke_detector_test_counter(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test HomematicipSmokeDetectorTestCounter."""
    entity_id = "sensor.rauchwarnmelder_smoke_test_counter"
    entity_name = "Rauchwarnmelder Test counter"
    device_model = "HmIP-SWSD"

    # Pre-register the entity as enabled before platform loads
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "3014F7110000000000000018_smoke_test_counter",
        suggested_object_id="rauchwarnmelder_smoke_test_counter",
        disabled_by=None,
    )

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Rauchwarnmelder"]
    )

    await hass.async_block_till_done()

    ha_state, _hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "5"
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )


async def test_hmip_soil_moisture_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipSoilMoistureSensor."""
    entity_id = "sensor.soil_sensor_soil_moisture"
    entity_name = "Soil Sensor Soil Moisture"
    device_model = "ELV-SH-SMSI"

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Soil Sensor"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "56"
    assert ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    await async_manipulate_test_data(hass, hmip_device, "soilMoisture", 75, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "75"


async def test_hmip_soil_temperature_sensor(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipSoilTemperatureSensor."""
    entity_id = "sensor.soil_sensor_soil_temperature"
    entity_name = "Soil Sensor Soil Temperature"
    device_model = "ELV-SH-SMSI"

    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Soil Sensor"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "21.5"
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    await async_manipulate_test_data(
        hass, hmip_device, "soilTemperature", 18.3, channel=1
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "18.3"


@pytest.mark.parametrize(
    ("entity_id", "entity_name", "attribute", "value", "new_value"),
    [
        ("sensor.zisterne_distance", "Zisterne Distance", "distance", "30.8", 39.4),
        (
            "sensor.zisterne_height",
            "Zisterne Height",
            "calculatedHeight",
            "619.2",
            610.6,
        ),
    ],
)
async def test_hmip_ultrasonic_distance_sensor(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_id: str,
    entity_name: str,
    attribute: str,
    value: str,
    new_value: float,
) -> None:
    """Test the ELV-SH-DUSI distance and height sensors."""
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Zisterne"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, "ELV-SH-DUSI"
    )

    assert ha_state.state == value
    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.CENTIMETERS
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    assert (
        ha_state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DISTANCE
    )

    await async_manipulate_test_data(hass, hmip_device, attribute, new_value)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == str(new_value)


@pytest.mark.parametrize(
    ("device_data_fixture", "device_label", "entity_id", "device_model", "channel"),
    [
        (
            "wall_mounted_thermostat_with_carbon_device_data",
            "Wandthermostat mit CO2",
            "sensor.wandthermostat_mit_co2_carbon_dioxide",
            "HmIP-WGTC",
            3,
        ),
        (
            "carbon_dioxide_sensor_device_data",
            "CO2 Sensor miko ",
            "sensor.co2_sensor_miko_carbon_dioxide",
            "HmIP-SCTH230",
            1,
        ),
    ],
)
async def test_hmip_carbon_dioxide_sensor(
    hass: HomeAssistant,
    default_mock_hap_factory: HomematicipHAP,
    request: pytest.FixtureRequest,
    device_data_fixture: str,
    device_label: str,
    entity_id: str,
    device_model: str,
    channel: int,
) -> None:
    """Test the carbon dioxide sensor on both channel types."""
    device_data = request.getfixturevalue(device_data_fixture)
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[device_label], extra_devices=[device_data]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, f"{device_label} Carbon dioxide", device_model
    )

    assert (
        ha_state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfRatio.PARTS_PER_MILLION
    )
    assert (
        ha_state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    await async_manipulate_test_data(
        hass,
        hmip_device,
        "carbonDioxideConcentration",
        812.0,
        channel=channel,
        channel_real_index=channel,
    )
    assert hass.states.get(entity_id).state == "812.0"


async def test_hmip_wall_mounted_thermostat_with_carbon_climate_sensors(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    wall_mounted_thermostat_with_carbon_device_data: dict[str, Any],
) -> None:
    """Test the climate sensors of the wall thermostat with carbon dioxide."""
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wandthermostat mit CO2"],
        extra_devices=[wall_mounted_thermostat_with_carbon_device_data],
    )

    for key, state in (
        ("temperature", "22.6"),
        ("humidity", "48"),
        ("absolute_humidity", "9619.85188990607"),
    ):
        entity_id = f"sensor.wandthermostat_mit_co2_{key}"
        assert hass.states.get(entity_id).state == state
        assert (
            entity_registry.async_get(entity_id).unique_id
            == f"3014F711000000000000WGTC_1_{key}"
        )


async def test_hmip_client_role_sensor(
    hass: HomeAssistant,
    mock_connection,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the role of the own client, shown on the access point of the entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="3014F711A000000BAD0CAAAA",
        data={
            HMIPC_HAPID: "3014F711A000000BAD0CAAAA",
            HMIPC_AUTHTOKEN: AUTH_TOKEN,
            HMIPC_NAME: "",
            HMIPC_CLIENT_ID: "00000000-0000-0000-0000-000000000000",
        },
    )
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS", [Platform.SENSOR]
    ):
        mock_hap = await HomeFactory(hass, mock_connection, entry).async_get_mock_hap(
            test_devices=["AP1", "HOME_CONTROL_ACCESS_POINT"], test_groups=[]
        )

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    client = mock_hap.home.search_client_by_id("00000000-0000-0000-0000-000000000000")
    client.userRole = UserRole.USER
    client.fire_update_event()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ap1_client_role").state == "user"


async def test_hmip_client_role_sensor_without_client_id(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Entries set up before the client ID was stored get no role sensor."""
    await default_mock_hap_factory.async_get_mock_hap(test_devices=["AP1"])

    assert not [
        state.entity_id
        for state in hass.states.async_all("sensor")
        if state.entity_id.endswith("_client_role")
    ]


async def test_hmip_sensor_unknown_device_type(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test a device type the library does not know gets its weather sensors."""
    fixture = await async_load_json_object_fixture(
        hass, "homematicip_cloud.json", DOMAIN
    )
    device_data = fixture["devices"]["3014F711AAAA000000000001"]
    device_data.update(
        id="3014F711000000000000UNKN", label="Unknown sensor", type="NEW_SENSOR"
    )
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown sensor"], extra_devices=[device_data]
    )

    assert hass.states.get("sensor.unknown_sensor_temperature").state == "15.4"
    assert hass.states.get("sensor.unknown_sensor_wind_speed").state == "2.6"
    assert hass.states.get("sensor.unknown_sensor_today_rain").state == "6.5"


@pytest.mark.parametrize(
    ("device_id", "unique_ids"),
    [
        ("3014F711AAAA000000000004", ["1_window_state"]),
        ("3014F711000000000000TACO", ["1_temperature", "2_tilt_angle", "2_tilt_state"]),
        (
            "3014F71100000000000SHWSM",
            ["1_water_flow", "1_water_volume", "1_water_volume_since_open"],
        ),
        ("3014F7110000000000ESIGAS", ["1_esi_gas_flow", "1_esi_gas_volume"]),
        ("3014F7110000000000ESIIE3", ["1_esi_led_energy_high", "1_esi_led_power"]),
        ("3014F7110000000000000SMS", ["1_soil_moisture", "1_soil_temperature"]),
    ],
)
async def test_hmip_sensor_class_unknown_device_type(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    device_id: str,
    unique_ids: list[str],
) -> None:
    """Test a device type the library does not know gets its channel sensors."""
    fixture = await async_load_json_object_fixture(
        hass, "homematicip_cloud.json", DOMAIN
    )
    device_data = fixture["devices"][device_id]
    device_data.update(id="3014F711000000000000UNKN", label="Unknown", type="NEW")
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown"], extra_devices=[device_data]
    )

    assert sorted(
        entry.unique_id
        for entry in entity_registry.entities.values()
        if entry.domain == "sensor"
        and entry.unique_id.startswith("3014F711000000000000UNKN")
    ) == [f"3014F711000000000000UNKN_{unique_id}" for unique_id in unique_ids]


async def test_hmip_window_state_unknown_device_type(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test the window state of an unknown device is read from its channel."""
    fixture = await async_load_json_object_fixture(
        hass, "homematicip_cloud.json", DOMAIN
    )
    device_data = fixture["devices"]["3014F711AAAA000000000004"]
    device_data.update(id="3014F711000000000000UNKN", label="Unknown", type="NEW")
    device_data["functionalChannels"]["1"]["windowState"] = "TILTED"
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown"], extra_devices=[device_data]
    )

    assert hass.states.get("sensor.unknown_window_state").state == "tilted"


async def test_hmip_smoke_detector_sensor_unknown_device_type(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unknown device type gets the smoke detector sensors of its channel."""
    fixture = await async_load_json_object_fixture(
        hass, "homematicip_cloud.json", DOMAIN
    )
    device_data = fixture["devices"]["3014F7110000000000000018"]
    device_data.update(id="3014F711000000000000UNKN", label="Unknown", type="NEW")
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "3014F711000000000000UNKN_dirt_level",
        suggested_object_id="unknown_dirt_level",
        disabled_by=None,
    )
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown"], extra_devices=[device_data]
    )

    assert sorted(
        entry.unique_id
        for entry in entity_registry.entities.values()
        if entry.domain == "sensor"
        and entry.unique_id.startswith("3014F711000000000000UNKN")
    ) == [
        "3014F711000000000000UNKN_dirt_level",
        "3014F711000000000000UNKN_last_smoke_alarm",
        "3014F711000000000000UNKN_last_smoke_test",
        "3014F711000000000000UNKN_smoke_alarm_counter",
        "3014F711000000000000UNKN_smoke_test_counter",
    ]
    assert hass.states.get("sensor.unknown_dirt_level").state == "15.0"


async def test_hmip_sensor_second_channel_of_same_kind(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a second channel of the same kind gets its own sensor."""
    fixture = await async_load_json_object_fixture(
        hass, "homematicip_cloud.json", DOMAIN
    )
    device_data = fixture["devices"]["3014F711AAAA000000000002"]
    device_data["functionalChannels"]["2"] = dict(
        device_data["functionalChannels"]["1"], index=2, actualTemperature=7.5
    )
    device_data.update(id="3014F711000000000000TWO2", label="Two climate channels")
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Two climate channels"], extra_devices=[device_data]
    )

    states = {
        entry.unique_id: hass.states.get(entry.entity_id).state
        for entry in entity_registry.entities.values()
        if entry.unique_id.endswith("_temperature")
    }
    assert states == {
        "3014F711000000000000TWO2_1_temperature": "15.1",
        "3014F711000000000000TWO2_2_temperature": "7.5",
    }


async def test_hmip_sensor_unique_ids(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that every sensor keeps its unique id."""
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=None, test_groups=None
    )

    assert {
        entry.entity_id: entry.unique_id
        for entry in entity_registry.entities.values()
        if entry.domain == "sensor"
    } == {
        "sensor.ap1_duty_cycle": "3014F711A000000BAD0CAAAA_0_duty_cycle",
        "sensor.ausschalter_terrasse_bewegungsmelder_energy": "3014F7110000000000000109_1_energy",
        "sensor.ausschalter_terrasse_bewegungsmelder_power": "3014F7110000000000000109_1_power",
        "sensor.aussen_kuche_illuminance": "3014F71100000000000BBB17_1_illuminance",
        "sensor.badezimmer_prasenzmelder_illuminance": "3014F711000000000000WSPI_1_illuminance",
        "sensor.balkon_heizung_heating": "3014F7110000000000000017_1_valve_position",
        "sensor.balkon_heizung_temperature": "3014F7110000000000000017_1_temperature",
        "sensor.bewaesserungsaktor_currentwaterflow": "3014F71100000000000SHWSM_1_water_flow",
        "sensor.bewaesserungsaktor_watervolume": "3014F71100000000000SHWSM_1_water_volume",
        "sensor.bewaesserungsaktor_watervolumesinceopen": "3014F71100000000000SHWSM_1_water_volume_since_open",
        "sensor.bewegungsmelder_fur_55er_rahmen_innen_illuminance": "3014F711000000000AAAAA25_1_illuminance",
        "sensor.bewegungsmelder_haustur_illuminance": "3014F711000000000SMO230A_1_illuminance",
        "sensor.brunnen_energy": "3014F7110000000000000009_1_energy",
        "sensor.brunnen_power": "3014F7110000000000000009_1_power",
        "sensor.buro_energy": "3014F7110000000000000010_1_energy",
        "sensor.buro_power": "3014F7110000000000000010_1_power",
        "sensor.bwth_1_absolute_humidity": "3014F7110000000000000055_1_absolute_humidity",
        "sensor.bwth_1_humidity": "3014F7110000000000000055_1_humidity",
        "sensor.bwth_1_temperature": "3014F7110000000000000055_1_temperature",
        "sensor.co2_sensor_miko_carbon_dioxide": "3014F711000000000SCTH230_1_carbon_dioxide",
        "sensor.co2_sensor_wohnen_absolute_humidity": "3014F71100000000000SCTHD_1_absolute_humidity",
        "sensor.co2_sensor_wohnen_carbon_dioxide": "3014F71100000000000SCTHD_1_carbon_dioxide",
        "sensor.co2_sensor_wohnen_humidity": "3014F71100000000000SCTHD_1_humidity",
        "sensor.co2_sensor_wohnen_temperature": "3014F71100000000000SCTHD_1_temperature",
        "sensor.deckenlicht_energy": "3014F7110000000000000BSI_1_energy",
        "sensor.deckenlicht_power": "3014F7110000000000000BSI_1_power",
        "sensor.elvshctv_absolute_humidity": "3014F71100000000000SVCTH_1_absolute_humidity",
        "sensor.elvshctv_humidity": "3014F71100000000000SVCTH_1_humidity",
        "sensor.elvshctv_temperature": "3014F71100000000000SVCTH_1_temperature",
        "sensor.esi_gas_currentgasflow": "3014F7110000000000ESIGAS_1_esi_gas_flow",
        "sensor.esi_gas_gasvolume": "3014F7110000000000ESIGAS_1_esi_gas_volume",
        "sensor.esi_iec2_currentpowerconsumption": "3014F711000000000ESIIEC2_1_esi_iec_power",
        "sensor.esi_iec2_energy_counter_usage_high_tariff": "3014F711000000000ESIIEC2_1_esi_iec_energy_high",
        "sensor.esi_iec2_energy_counter_usage_low_tariff": "3014F711000000000ESIIEC2_1_esi_iec_energy_low",
        "sensor.esi_i_gas_gas_flow": "3014F7110000000000ESIIGA_1_gas_flow",
        "sensor.esi_i_gas_gas_volume": "3014F7110000000000ESIIGA_1_gas_volume",
        "sensor.esi_i_water_water_volume": "3014F7110000000000ESIIWA_1_water_volume",
        "sensor.esi_iec_currentpowerconsumption": "3014F7110000000000ESIIEC_1_esi_iec_power",
        "sensor.esi_iec_energy_counter_input_single_tariff": "3014F7110000000000ESIIEC_1_esi_iec_energy_input",
        "sensor.esi_iec_energy_counter_usage_high_tariff": "3014F7110000000000ESIIEC_1_esi_iec_energy_high",
        "sensor.esi_iec_energy_counter_usage_low_tariff": "3014F7110000000000ESIIEC_1_esi_iec_energy_low",
        "sensor.esi_led_currentpowerconsumption": "3014F7110000000000ESIIE3_1_esi_led_power",
        "sensor.esi_led_energy_counter_usage_high_tariff": "3014F7110000000000ESIIE3_1_esi_led_energy_high",
        "sensor.fenstergriffsensor_window_state": "3014F711AAAA000000000004_1_window_state",
        "sensor.floor_heating_controller_8_channels_motorised_heating_circuit_2": "3014F7110000000000000040_2_ftb_valve_position",
        "sensor.floor_heating_controller_8_channels_motorised_valve_position_1": "3014F7110000000000000040_1_ftb_valve_position",
        "sensor.floor_heating_controller_8_channels_motorised_valve_position_3": "3014F7110000000000000040_3_ftb_valve_position",
        "sensor.floor_heating_controller_8_channels_motorised_valve_position_4": "3014F7110000000000000040_4_ftb_valve_position",
        "sensor.floor_heating_controller_8_channels_motorised_valve_position_5": "3014F7110000000000000040_5_ftb_valve_position",
        "sensor.floor_heating_controller_8_channels_motorised_valve_position_6": "3014F7110000000000000040_6_ftb_valve_position",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_1": "3014F7110000000000000040_1_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_3": "3014F7110000000000000040_3_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_4": "3014F7110000000000000040_4_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_5": "3014F7110000000000000040_5_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_6": "3014F7110000000000000040_6_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_7": "3014F7110000000000000040_7_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_8": "3014F7110000000000000040_8_ftb_valve_state",
        "sensor.floor_heating_controller_8_channels_motorised_valve_state_heating_circuit_2": "3014F7110000000000000040_2_ftb_valve_state",
        "sensor.flur_bewegungsmelder_tur_illuminance": "3014F71100000000000SMI55_1_illuminance",
        "sensor.flur_oben_energy": "3014F7110000000000000108_1_energy",
        "sensor.flur_oben_power": "3014F7110000000000000108_1_power",
        "sensor.fussbodenheizungsaktor_heizkreislauf_10_og_az_rechts": "3014F7110000000000000049_10_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_11_og_az_links": "3014F7110000000000000049_11_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_12_og_bad_heizkorper": "3014F7110000000000000049_12_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_1_og_bad_r": "3014F7110000000000000049_1_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_2_og_bad_l": "3014F7110000000000000049_2_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_3_og_wz_rechts": "3014F7110000000000000049_3_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_4_og_wz_mitte_rechts": "3014F7110000000000000049_4_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_5_og_wz_mitte_links": "3014F7110000000000000049_5_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_6_og_wz_links": "3014F7110000000000000049_6_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_7_og_kuche": "3014F7110000000000000049_7_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_8_og_sz_rechts": "3014F7110000000000000049_8_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_heizkreislauf_9_og_sz_links": "3014F7110000000000000049_9_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_position_1": "3014F7110000000000BBBBB1_1_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_position_2": "3014F7110000000000BBBBB1_2_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_position_3": "3014F7110000000000BBBBB1_3_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_position_4": "3014F7110000000000BBBBB1_4_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_position_5": "3014F7110000000000BBBBB1_5_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_position_6": "3014F7110000000000BBBBB1_6_ftb_valve_position",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_1_og_bad_r": "3014F7110000000000000049_1_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_2_og_bad_l": "3014F7110000000000000049_2_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_3_og_wz_rechts": "3014F7110000000000000049_3_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_4_og_wz_mitte_rechts": "3014F7110000000000000049_4_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_5_og_wz_mitte_links": "3014F7110000000000000049_5_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_6_og_wz_links": "3014F7110000000000000049_6_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_7_og_kuche": "3014F7110000000000000049_7_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_8_og_sz_rechts": "3014F7110000000000000049_8_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_9_og_sz_links": "3014F7110000000000000049_9_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_10_og_az_rechts": "3014F7110000000000000049_10_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_11_og_az_links": "3014F7110000000000000049_11_ftb_valve_state",
        "sensor.fussbodenheizungsaktor_valve_state_heizkreislauf_12_og_bad_heizkorper": "3014F7110000000000000049_12_ftb_valve_state",
        "sensor.garage_neigungs_und_erschutterungssensor_tilt_angle": "3014F7110TILTVIBRATIONSENSOR_1_tilt_angle",
        "sensor.garage_neigungs_und_erschutterungssensor_tilt_state": "3014F7110TILTVIBRATIONSENSOR_1_tilt_state",
        "sensor.heizkoerper_heating": "3014F7110000000000000027_1_valve_position",
        "sensor.heizkoerper_temperature": "3014F7110000000000000027_1_temperature",
        "sensor.heizkoerperthermostat_heating": "3014F7110000000000000028_1_valve_position",
        "sensor.heizkoerperthermostat_temperature": "3014F7110000000000000028_1_temperature",
        "sensor.heizkorperthermostat2_heating": "3014F7110000000000000013_1_valve_position",
        "sensor.heizkorperthermostat2_temperature": "3014F7110000000000000013_1_temperature",
        "sensor.heizkorperthermostat3_heating": "3014F7110000000000000016_1_valve_position",
        "sensor.heizkorperthermostat3_temperature": "3014F7110000000000000016_1_temperature",
        "sensor.heizkorperthermostat4_heating": "3014F71100000000ETRV0013_1_valve_position",
        "sensor.heizkorperthermostat4_temperature": "3014F71100000000ETRV0013_1_temperature",
        "sensor.heizkorperthermostat_heating": "3014F7110000000000000012_1_valve_position",
        "sensor.heizkorperthermostat_schlafzimmer_heating": "3014F7110000000000ETRVCL_1_valve_position",
        "sensor.heizkorperthermostat_schlafzimmer_temperature": "3014F7110000000000ETRVCL_1_temperature",
        "sensor.heizkorperthermostat_temperature": "3014F7110000000000000012_1_temperature",
        "sensor.heizung_heating": "3014F7110000000000000011_1_valve_position",
        "sensor.heizung_temperature": "3014F7110000000000000011_1_temperature",
        "sensor.hmip_hcu_duty_cycle": "3014F7110000000000000HCU_0_duty_cycle",
        "sensor.home_control_access_point_duty_cycle": "3014F711A000000BAD0C0DED_0_duty_cycle",
        "sensor.home_control_access_point_two_duty_cycle": "3014F711000000000000HAP2_0_duty_cycle",
        "sensor.kuche_heizung_heating": "3014F7110000000000000014_1_valve_position",
        "sensor.kuche_heizung_temperature": "3014F7110000000000000014_1_temperature",
        "sensor.lichtsensor_nord_illuminance": "3014F711SLO0000000000026_1_illuminance",
        "sensor.neigungssensor_tor_tilt_angle": "3014F7110000000000000CTV_1_tilt_angle",
        "sensor.neigungssensor_tor_tilt_state": "3014F7110000000000000CTV_1_tilt_state",
        "sensor.pc_energy": "3014F7110000000000000008_1_energy",
        "sensor.pc_power": "3014F7110000000000000008_1_power",
        "sensor.rauchwarnmelder_alarm_counter": "3014F7110000000000000018_smoke_alarm_counter",
        "sensor.rauchwarnmelder_dirt_level": "3014F7110000000000000018_dirt_level",
        "sensor.rauchwarnmelder_last_alarm": "3014F7110000000000000018_last_smoke_alarm",
        "sensor.rauchwarnmelder_last_test": "3014F7110000000000000018_last_smoke_test",
        "sensor.rauchwarnmelder_test_counter": "3014F7110000000000000018_smoke_test_counter",
        "sensor.raumbediengerat_absolute_humidity": "3014F711000BBBB000000000_1_absolute_humidity",
        "sensor.raumbediengerat_analog_temperature": "3014F711000000BBBB000005_1_temperature",
        "sensor.raumbediengerat_humidity": "3014F711000BBBB000000000_1_humidity",
        "sensor.raumbediengerat_temperature": "3014F711000BBBB000000000_1_temperature",
        "sensor.schalt_mess_kabel_energy": "3014F71100000000000PSMCO_1_energy",
        "sensor.schalt_mess_kabel_power": "3014F71100000000000PSMCO_1_power",
        "sensor.schlafzimmer_thermostat_absolute_humidity": "3014F7110000000000000WTH_1_absolute_humidity",
        "sensor.schlafzimmer_thermostat_humidity": "3014F7110000000000000WTH_1_humidity",
        "sensor.schlafzimmer_thermostat_temperature": "3014F7110000000000000WTH_1_temperature",
        "sensor.soil_sensor_soil_moisture": "3014F7110000000000000SMS_1_soil_moisture",
        "sensor.soil_sensor_soil_temperature": "3014F7110000000000000SMS_1_soil_temperature",
        "sensor.spdr_1": "3014F7110000000000000054_1_passage_counter",
        "sensor.spi_1_illuminance": "3014F711AAAAAAAAAAAAAA51_1_illuminance",
        "sensor.ste2_channel_1_temperature": "3014F7110000000000STE2015_1_temperature_external_ch1",
        "sensor.ste2_channel_2_temperature": "3014F7110000000000STE2015_1_temperature_external_ch2",
        "sensor.ste2_delta_temperature": "3014F7110000000000STE2015_1_temperature_external_delta",
        "sensor.temperatur_und_luftfeuchtigkeitssensor_aussen_absolute_humidity": "3014F711AAAA000000000002_1_absolute_humidity",
        "sensor.temperatur_und_luftfeuchtigkeitssensor_aussen_humidity": "3014F711AAAA000000000002_1_humidity",
        "sensor.temperatur_und_luftfeuchtigkeitssensor_aussen_temperature": "3014F711AAAA000000000002_1_temperature",
        "sensor.thermostat_eg_wohnzimmer_absolute_humidity": "3014F71100000000000000WGT_1_absolute_humidity",
        "sensor.thermostat_eg_wohnzimmer_humidity": "3014F71100000000000000WGT_1_humidity",
        "sensor.thermostat_eg_wohnzimmer_temperature": "3014F71100000000000000WGT_1_temperature",
        "sensor.thermostat_evo_heating": "3014F7110000000000000E70_1_valve_position",
        "sensor.thermostat_evo_temperature": "3014F7110000000000000E70_1_temperature",
        "sensor.thermostat_schlafen_tal_absolute_humidity": "3014F711000000000000AAA5_1_absolute_humidity",
        "sensor.thermostat_schlafen_tal_humidity": "3014F711000000000000AAA5_1_humidity",
        "sensor.thermostat_schlafen_tal_temperature": "3014F711000000000000AAA5_1_temperature",
        "sensor.usb_switch_measuring_energy": "3014F711000000000000USBSM_1_energy",
        "sensor.usb_switch_measuring_power": "3014F711000000000000USBSM_1_power",
        "sensor.vor_ruecklauf_temperatur_channel_1_temperature": "3014F7110000000000ELVPTI2_1_temperature_external_ch1",
        "sensor.vor_ruecklauf_temperatur_channel_2_temperature": "3014F7110000000000ELVPTI2_1_temperature_external_ch2",
        "sensor.vor_ruecklauf_temperatur_delta_temperature": "3014F7110000000000ELVPTI2_1_temperature_external_delta",
        "sensor.wandthermostat2_absolute_humidity": "3014F7110000000000000024_1_absolute_humidity",
        "sensor.wandthermostat2_humidity": "3014F7110000000000000024_1_humidity",
        "sensor.wandthermostat2_temperature": "3014F7110000000000000024_1_temperature",
        "sensor.wandthermostat3_absolute_humidity": "3014F7110000000000000025_1_absolute_humidity",
        "sensor.wandthermostat3_humidity": "3014F7110000000000000025_1_humidity",
        "sensor.wandthermostat3_temperature": "3014F7110000000000000025_1_temperature",
        "sensor.wandthermostat4_absolute_humidity": "3014F7110000000000000023_1_absolute_humidity",
        "sensor.wandthermostat4_humidity": "3014F7110000000000000023_1_humidity",
        "sensor.wandthermostat4_temperature": "3014F7110000000000000023_1_temperature",
        "sensor.wandthermostat_absolute_humidity": "3014F7110000000000000022_1_absolute_humidity",
        "sensor.wandthermostat_humidity": "3014F7110000000000000022_1_humidity",
        "sensor.wandthermostat_mit_co2_absolute_humidity": "3014F711000000000000WGTC_1_absolute_humidity",
        "sensor.wandthermostat_mit_co2_carbon_dioxide": "3014F711000000000000WGTC_3_carbon_dioxide",
        "sensor.wandthermostat_mit_co2_humidity": "3014F711000000000000WGTC_1_humidity",
        "sensor.wandthermostat_mit_co2_temperature": "3014F711000000000000WGTC_1_temperature",
        "sensor.wandthermostat_temperature": "3014F7110000000000000022_1_temperature",
        "sensor.wasserstopp_water_flow": "3014F7110000000000000WSS_1_water_flow",
        "sensor.wassertemperatursensor_temperature": "3014F711000000000000TACO_1_temperature",
        "sensor.wassertemperatursensor_tilt_angle": "3014F711000000000000TACO_2_tilt_angle",
        "sensor.wassertemperatursensor_tilt_state": "3014F711000000000000TACO_2_tilt_state",
        "sensor.weather_sensor_plus_absolute_humidity": "3014F7110000000000000038_1_absolute_humidity",
        "sensor.weather_sensor_plus_humidity": "3014F7110000000000000038_1_humidity",
        "sensor.weather_sensor_plus_illuminance": "3014F7110000000000000038_1_illuminance",
        "sensor.weather_sensor_plus_temperature": "3014F7110000000000000038_1_temperature",
        "sensor.weather_sensor_plus_today_rain": "3014F7110000000000000038_1_today_rain",
        "sensor.weather_sensor_plus_wind_speed": "3014F7110000000000000038_1_wind_speed",
        "sensor.wettersensor_absolute_humidity": "3014F711AAAA000000000003_1_absolute_humidity",
        "sensor.wettersensor_humidity": "3014F711AAAA000000000003_1_humidity",
        "sensor.wettersensor_illuminance": "3014F711AAAA000000000003_1_illuminance",
        "sensor.wettersensor_pro_absolute_humidity": "3014F711AAAA000000000001_1_absolute_humidity",
        "sensor.wettersensor_pro_humidity": "3014F711AAAA000000000001_1_humidity",
        "sensor.wettersensor_pro_illuminance": "3014F711AAAA000000000001_1_illuminance",
        "sensor.wettersensor_pro_temperature": "3014F711AAAA000000000001_1_temperature",
        "sensor.wettersensor_pro_today_rain": "3014F711AAAA000000000001_1_today_rain",
        "sensor.wettersensor_pro_wind_speed": "3014F711AAAA000000000001_1_wind_speed",
        "sensor.wettersensor_temperature": "3014F711AAAA000000000003_1_temperature",
        "sensor.wettersensor_wind_speed": "3014F711AAAA000000000003_1_wind_speed",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_arbeitszimmer_heizkreislauf_10": "3014F7110000000000000053_10_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_arbeitszimmer_heizkreislauf_9": "3014F7110000000000000053_9_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_badezimmer_heizkreislauf_6": "3014F7110000000000000053_6_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_schlafzimmer_heizkreislauf_7": "3014F7110000000000000053_7_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_schlafzimmer_heizkreislauf_8": "3014F7110000000000000053_8_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_tanzzimmer_heizkreislauf_1": "3014F7110000000000000053_1_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_11": "3014F7110000000000000053_11_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_12": "3014F7110000000000000053_12_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_arbeitszimmer_heizkreislauf_10": "3014F7110000000000000053_10_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_arbeitszimmer_heizkreislauf_9": "3014F7110000000000000053_9_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_badezimmer_heizkreislauf_6": "3014F7110000000000000053_6_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_schlafzimmer_heizkreislauf_7": "3014F7110000000000000053_7_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_schlafzimmer_heizkreislauf_8": "3014F7110000000000000053_8_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_tanzzimmer_heizkreislauf_1": "3014F7110000000000000053_1_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_wc_heizkreislauf_2": "3014F7110000000000000053_2_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_wohnzimmer_heizkreislauf_3": "3014F7110000000000000053_3_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_wohnzimmer_heizkreislauf_4": "3014F7110000000000000053_4_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_valve_state_wohnzimmer_heizkreislauf_5": "3014F7110000000000000053_5_ftb_valve_state",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_wc_heizkreislauf_2": "3014F7110000000000000053_2_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_wohnzimmer_heizkreislauf_3": "3014F7110000000000000053_3_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_wohnzimmer_heizkreislauf_4": "3014F7110000000000000053_4_ftb_valve_position",
        "sensor.wired_fussbodenheizungsaktor_12_fach_motorisch_wohnzimmer_heizkreislauf_5": "3014F7110000000000000053_5_ftb_valve_position",
        "sensor.wohnzimmer_3_heating": "3014F71100000000ABCDEF10_1_valve_position",
        "sensor.wohnzimmer_3_temperature": "3014F71100000000ABCDEF10_1_temperature",
        "sensor.wohnzimmer_heizung_heating": "3014F7110000000000000015_1_valve_position",
        "sensor.wohnzimmer_heizung_temperature": "3014F7110000000000000015_1_temperature",
        "sensor.wohnzimmer_illuminance": "3014F711000000000000BB11_1_illuminance",
        "sensor.zisterne_distance": "3014F711000000000000DUSI_1_distance",
        "sensor.zisterne_height": "3014F711000000000000DUSI_1_height",
    }
