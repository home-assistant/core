"""Tests for the ecobee thermostat sensor platform."""

from typing import Any

from pyecobee.const import ECOBEE_STATE_CALIBRATING, ECOBEE_STATE_UNKNOWN
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.ecobee.const import DOMAIN as ECOBEE_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.const import STATE_UNKNOWN, UnitOfDensity, UnitOfRatio
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import setup_platform

THERMOSTAT_VOC_ENTITY_ID = "sensor.ecobee_volatile_organic_compounds"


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


@pytest.mark.parametrize(
    ("unique_id", "default_entity_id", "custom_object_id", "custom_name"),
    [
        pytest.param(
            "8675309-ei:0-volatile_organic_compounds",
            THERMOSTAT_VOC_ENTITY_ID,
            "living_room_voc",
            "Living room VOC",
            id="thermostat_voc",
        ),
        pytest.param(
            "WKRP-volatile_organic_compounds",
            "sensor.remote_sensor_1_volatile_organic_compounds",
            "bedroom_voc",
            "Bedroom VOC",
            id="remote_code_voc",
        ),
    ],
)
async def test_existing_voc_registry_entry_reused(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    unique_id: str,
    default_entity_id: str,
    custom_object_id: str,
    custom_name: str,
) -> None:
    """Test pre-existing VOC registry entries retain entity ID and customizations."""
    seeded = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        ECOBEE_DOMAIN,
        unique_id,
        suggested_object_id=custom_object_id,
        original_device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
        unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
    )
    entity_registry.async_update_entity(seeded.entity_id, name=custom_name)

    config_entry = await setup_platform(hass, SENSOR_DOMAIN)

    reused = entity_registry.async_get(seeded.entity_id)
    assert reused is not None
    assert reused.config_entry_id == config_entry.entry_id
    assert reused.name == custom_name
    assert (
        reused.original_device_class
        == SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
    )
    assert reused.unit_of_measurement == UnitOfRatio.PARTS_PER_BILLION
    assert entity_registry.async_get(default_entity_id) is None

    state = hass.states.get(seeded.entity_id)
    assert state is not None
    assert state.state == "240"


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
) -> None:
    """Test calibrating and unknown VOC runtime values map to STATE_UNKNOWN."""
    await setup_platform(hass, SENSOR_DOMAIN)

    state = hass.states.get(THERMOSTAT_VOC_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
