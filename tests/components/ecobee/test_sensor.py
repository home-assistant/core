"""The test for the ecobee thermostat sensor module."""

from typing import Any

from pyecobee.const import ECOBEE_STATE_CALIBRATING, ECOBEE_STATE_UNKNOWN
import pytest
from pytest_homeassistant.common import load_json_object_fixture
from requests_mock import Mocker

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNKNOWN,
    Platform,
    UnitOfRatio,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import setup_platform


def _build_air_quality_payload(
    *,
    co2: int | str = 650,
    voc: int | str = 240,
    aq_score: int | str = 42,
    include_remote_voc: bool = False,
) -> dict[str, Any]:
    """Build an ecobee API fixture payload with air quality capabilities."""
    data = load_json_object_fixture("ecobee-data.json", "ecobee")
    thermostat = data["thermostatList"][0]
    thermostat["modelNumber"] = "aresSmart"
    thermostat["runtime"]["actualCO2"] = co2
    thermostat["runtime"]["actualVOC"] = voc
    thermostat["runtime"]["actualAQScore"] = aq_score
    thermostat["remoteSensors"][0]["capability"].extend(
        [
            {"id": "3", "type": "co2PPM", "value": str(co2)},
            {"id": "4", "type": "vocPPM", "value": str(voc)},
            {"id": "5", "type": "airQuality", "value": str(aq_score)},
        ]
    )
    if include_remote_voc:
        thermostat["remoteSensors"][1]["capability"].append(
            {"id": "3", "type": "vocPPM", "value": str(voc)}
        )
    return data


async def test_air_quality_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    requests_mock: Mocker,
) -> None:
    """Test ecobee VOC, CO2, and air quality sensors and preserved unique_ids."""
    requests_mock.get(
        "https://api.ecobee.com/1/thermostat",
        json=_build_air_quality_payload(),
    )

    await setup_platform(hass, Platform.SENSOR)

    voc_state = hass.states.get("sensor.ecobee_volatile_organic_compounds")
    assert voc_state is not None
    assert voc_state.state == "240"
    assert (
        voc_state.attributes[ATTR_DEVICE_CLASS]
        == SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
    )
    assert (
        voc_state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfRatio.PARTS_PER_BILLION
    )
    assert (
        voc_state.attributes[ATTR_FRIENDLY_NAME] == "ecobee Volatile organic compounds"
    )

    voc_entry = entity_registry.async_get("sensor.ecobee_volatile_organic_compounds")
    assert voc_entry is not None
    assert voc_entry.unique_id == "8675309-ei:0-volatile_organic_compounds"

    co2_state = hass.states.get("sensor.ecobee_carbon_dioxide")
    assert co2_state is not None
    assert co2_state.state == "650"
    assert co2_state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.CO2
    assert (
        co2_state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfRatio.PARTS_PER_MILLION
    )
    co2_entry = entity_registry.async_get("sensor.ecobee_carbon_dioxide")
    assert co2_entry is not None
    assert co2_entry.unique_id == "8675309-ei:0-carbon_dioxide"

    aqi_state = hass.states.get("sensor.ecobee_air_quality_index")
    assert aqi_state is not None
    assert aqi_state.state == "42"
    assert aqi_state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.AQI
    aqi_entry = entity_registry.async_get("sensor.ecobee_air_quality_index")
    assert aqi_entry is not None
    assert aqi_entry.unique_id == "8675309-ei:0-aqi"

    remote_temp_entry = entity_registry.async_get("sensor.remote_sensor_1_temperature")
    assert remote_temp_entry is not None
    assert remote_temp_entry.unique_id == "WKRP-temperature"


async def test_code_sensor_voc_preserves_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    requests_mock: Mocker,
) -> None:
    """Test code-backed remote sensor unique_id preserves volatile_organic_compounds."""
    requests_mock.get(
        "https://api.ecobee.com/1/thermostat",
        json=_build_air_quality_payload(include_remote_voc=True),
    )

    await setup_platform(hass, Platform.SENSOR)

    remote_voc_state = hass.states.get(
        "sensor.remote_sensor_1_volatile_organic_compounds"
    )
    assert remote_voc_state is not None
    assert remote_voc_state.state == "240"
    assert (
        remote_voc_state.attributes[ATTR_DEVICE_CLASS]
        == SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
    )
    assert (
        remote_voc_state.attributes[ATTR_UNIT_OF_MEASUREMENT]
        == UnitOfRatio.PARTS_PER_BILLION
    )
    remote_voc_entry = entity_registry.async_get(
        "sensor.remote_sensor_1_volatile_organic_compounds"
    )
    assert remote_voc_entry is not None
    assert remote_voc_entry.unique_id == "WKRP-volatile_organic_compounds"


@pytest.mark.parametrize(
    "sentinel",
    [ECOBEE_STATE_CALIBRATING, ECOBEE_STATE_UNKNOWN, "unknown"],
)
async def test_air_quality_sentinels_map_to_unknown(
    hass: HomeAssistant,
    requests_mock: Mocker,
    sentinel: int | str,
) -> None:
    """Test calibrating and unknown runtime values map to STATE_UNKNOWN."""
    requests_mock.get(
        "https://api.ecobee.com/1/thermostat",
        json=_build_air_quality_payload(co2=sentinel, voc=sentinel, aq_score=sentinel),
    )

    await setup_platform(hass, Platform.SENSOR)

    for entity_id in (
        "sensor.ecobee_volatile_organic_compounds",
        "sensor.ecobee_carbon_dioxide",
        "sensor.ecobee_air_quality_index",
    ):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNKNOWN
