"""Tests for myuplink sensor module."""

from unittest.mock import MagicMock, patch

from myuplink import DevicePoint
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.myuplink.const import DOMAIN
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import EntityStateAttribute, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from . import setup_integration

PAST_HOUR_PARAMETER_IDS = (
    "25154",
    "25155",
    "25157",
    "25158",
    "25159",
    "25161",
    "25162",
    "25163",
)


def _energy_point(
    parameter_id: str,
    name: str,
    category: str = "Energy measure\u00adment",
) -> DevicePoint:
    """Return an energy device point."""
    return DevicePoint(
        {
            "category": category,
            "parameterId": parameter_id,
            "parameterName": name,
            "parameterUnit": "kWh",
            "writable": False,
            "timestamp": "2026-11-05T08:50:00+00:00",
            "value": 0.5,
            "strVal": "0.5kWh",
            "smartHomeCategories": [],
            "minValue": None,
            "maxValue": None,
            "stepValue": 1,
            "enumValues": [],
            "scaleValue": "1",
            "zoneId": None,
        }
    )


def _states(hass: HomeAssistant, name: str) -> list[State]:
    """Return the states of all sensors with this name (one per device)."""
    states = [
        state
        for state in hass.states.async_all("sensor")
        if state.attributes["friendly_name"].endswith(name)
    ]
    assert states, f"no sensor found for {name}"
    return states


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_past_hour_energy_uses_total_state_class(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test past-hour energy sensors use the total state class."""
    mock_myuplink_client.async_get_device_points.return_value = [
        *(
            _energy_point(parameter_id, f"Past hour sensor {parameter_id}")
            for parameter_id in PAST_HOUR_PARAMETER_IDS
        ),
        _energy_point("10077", "Current hour sensor"),
    ]

    with patch("homeassistant.components.myuplink.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    for parameter_id in PAST_HOUR_PARAMETER_IDS:
        for state in _states(hass, f"Past hour sensor {parameter_id}"):
            assert state.attributes["device_class"] == "energy"
            assert state.attributes["unit_of_measurement"] == "kWh"
            assert state.attributes["state_class"] == "total"

    for state in _states(hass, "Current hour sensor"):
        assert state.attributes["state_class"] == "total_increasing"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_past_hour_id_in_other_category_unchanged(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the same parameter id in another category keeps total_increasing."""
    mock_myuplink_client.async_get_device_points.return_value = [
        _energy_point("25154", "Other category sensor", category="NIBE S1155"),
    ]

    with patch("homeassistant.components.myuplink.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    for state in _states(hass, "Other category sensor"):
        assert state.attributes["state_class"] == "total_increasing"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_states(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensor state."""

    with patch("homeassistant.components.myuplink.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_myuplink_client")
@pytest.mark.parametrize(
    "load_device_points_file",
    ["device_points_nibe_smo20.json"],
)
async def test_sensor_smo20_extra_parameters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that SMO 20 exposes average outdoor temp and degree minutes."""

    with patch("homeassistant.components.myuplink.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    prefix = "robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff"
    outdoor_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{prefix}-40067"
    )
    degree_minutes_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{prefix}-40941"
    )
    assert outdoor_id is not None
    assert degree_minutes_id is not None

    outdoor = hass.states.get(outdoor_id)
    assert outdoor.state == "9.7"
    assert (
        outdoor.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        outdoor.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        outdoor.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    degree_minutes = hass.states.get(degree_minutes_id)
    assert degree_minutes.state == "-120"
    assert degree_minutes.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "DM"
    assert (
        degree_minutes.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    degree_minutes_entry = entity_registry.async_get(degree_minutes_id)
    assert degree_minutes_entry.options["sensor"]["suggested_display_precision"] == 0
    assert degree_minutes_entry.translation_key == "degree_minutes"
    assert degree_minutes.attributes[EntityStateAttribute.FRIENDLY_NAME].endswith(
        "Degree minutes"
    )
