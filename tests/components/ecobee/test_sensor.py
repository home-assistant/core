"""Tests for the ecobee thermostat sensor platform."""

from typing import Any

from pyecobee.const import ECOBEE_STATE_CALIBRATING, ECOBEE_STATE_UNKNOWN
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import setup_platform

THERMOSTAT_VOC_ENTITY_ID = "sensor.ecobee_volatile_organic_compounds"
REMOTE_VOC_ENTITY_ID = "sensor.remote_sensor_1_volatile_organic_compounds"
THERMOSTAT_CO2_ENTITY_ID = "sensor.ecobee_carbon_dioxide"
THERMOSTAT_AQI_ENTITY_ID = "sensor.ecobee_air_quality_index"
REMOTE_TEMP_ENTITY_ID = "sensor.remote_sensor_1_temperature"


@pytest.fixture
def voc_value() -> int | str:
    """Return the default thermostat actualVOC runtime value."""
    return 240


@pytest.fixture
def thermostat_data(
    thermostat_data: dict[str, Any],
    voc_value: int | str,
) -> dict[str, Any]:
    """Extend base ecobee API fixture payload with air quality capabilities.

    Real ecobee3_remote_sensor devices only report temperature and occupancy;
    a synthetic vocPPM capability is attached to the code-backed remote sensor
    to cover the ``code``-based branch in ``EcobeeSensor.unique_id``.
    """
    thermostat = thermostat_data["thermostatList"][0]
    thermostat["modelNumber"] = "aresSmart"
    thermostat["runtime"]["actualCO2"] = 650
    thermostat["runtime"]["actualVOC"] = voc_value
    thermostat["runtime"]["actualAQScore"] = 42
    thermostat["remoteSensors"][0]["capability"].extend(
        [
            {"id": "3", "type": "co2PPM", "value": "unknown"},
            {"id": "4", "type": "vocPPM", "value": "unknown"},
            {"id": "5", "type": "airQuality", "value": "unknown"},
        ]
    )
    thermostat["remoteSensors"][1]["capability"].append(
        {"id": "3", "type": "vocPPM", "value": "unknown"}
    )
    return thermostat_data


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all ecobee sensor entities and registry entries."""
    config_entry = await setup_platform(hass, SENSOR_DOMAIN)
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "expected_unique_id"),
    [
        pytest.param(
            THERMOSTAT_VOC_ENTITY_ID,
            "8675309-ei:0-volatile_organic_compounds",
            id="thermostat_voc",
        ),
        pytest.param(
            REMOTE_VOC_ENTITY_ID,
            "WKRP-volatile_organic_compounds",
            id="remote_code_voc",
        ),
        pytest.param(
            THERMOSTAT_CO2_ENTITY_ID,
            "8675309-ei:0-carbon_dioxide",
            id="thermostat_co2",
        ),
        pytest.param(
            THERMOSTAT_AQI_ENTITY_ID,
            "8675309-ei:0-aqi",
            id="thermostat_aqi",
        ),
        pytest.param(
            REMOTE_TEMP_ENTITY_ID,
            "WKRP-temperature",
            id="remote_code_temperature",
        ),
    ],
)
async def test_unique_ids_preserved(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    expected_unique_id: str,
) -> None:
    """Test built-in and code-backed sensors preserve expected unique_ids."""
    await setup_platform(hass, SENSOR_DOMAIN)

    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.unique_id == expected_unique_id


@pytest.mark.parametrize(
    "voc_value",
    [
        pytest.param(ECOBEE_STATE_CALIBRATING, id="calibrating"),
        pytest.param(ECOBEE_STATE_UNKNOWN, id="unknown_int"),
        pytest.param("unknown", id="unknown_str"),
    ],
)
async def test_voc_sentinels_map_to_unknown(
    hass: HomeAssistant,
    voc_value: int | str,
) -> None:
    """Test calibrating and unknown VOC runtime values map to STATE_UNKNOWN."""
    await setup_platform(hass, SENSOR_DOMAIN)

    state = hass.states.get(THERMOSTAT_VOC_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
