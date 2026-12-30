"""Test Control4 sensors."""

from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.control4.const import DOMAIN
from homeassistant.components.control4.coordinator import SCAN_INTERVAL
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from . import mock_director_variables, setup_integration

TEMPERATURE_ENTITY_ID = "sensor.residential_thermostat_v2_temperature"
HUMIDITY_ENTITY_ID = "sensor.residential_thermostat_v2_humidity"

pytestmark = pytest.mark.usefixtures(
    "mock_c4_account", "mock_climate_update_variables", "init_integration"
)


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.SENSOR]


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the Control4 integration for testing."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry


async def test_sensor_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of a thermostat."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "platforms",
    [
        pytest.param([Platform.CLIMATE], id="climate"),
        pytest.param([Platform.SENSOR], id="sensor"),
        pytest.param([Platform.CLIMATE, Platform.SENSOR], id="both"),
    ],
)
async def test_shared_device(
    device_registry: dr.DeviceRegistry, mock_config_entry: MockConfigEntry
) -> None:
    """Test climate and sensor entities describe their shared device alike."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "456"), mock_config_entry.entry_id
    )
    assert device
    assert (device.name, device.manufacturer, device.model) == (
        "Residential Thermostat V2",
        "Control4",
        "C4-TSTAT",
    )


@pytest.mark.parametrize(
    "mock_climate_variables", [{123: {"SCALE": "CELSIUS", "TEMPERATURE_C": 20.0}}]
)
async def test_celsius_thermostat(hass: HomeAssistant) -> None:
    """Test the reading of a Celsius thermostat is converted."""
    assert (state := hass.states.get(TEMPERATURE_ENTITY_ID))
    assert state.state == "68.0"


@pytest.mark.parametrize(
    ("mock_climate_variables", "expected_entity_ids"),
    [
        pytest.param({}, [], id="no_data"),
        pytest.param(
            {
                123: {
                    "SCALE": "FAHRENHEIT",
                    "TEMPERATURE_F": 71,
                    "HUMIDITY": None,
                }
            },
            [TEMPERATURE_ENTITY_ID],
            id="no_humidity",
        ),
    ],
)
async def test_only_reported_sensors_created(
    hass: HomeAssistant, expected_entity_ids: list[str]
) -> None:
    """Test sensors are only created for readings the thermostat reports."""
    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == expected_entity_ids


async def test_sensor_updates(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_c4_director: MagicMock,
    mock_climate_variables: dict[int, dict[str, Any]],
) -> None:
    """Test the sensors follow the thermostat and its availability."""
    mock_climate_variables[123]["TEMPERATURE_F"] = 70.0
    mock_climate_variables[123]["HUMIDITY"] = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(TEMPERATURE_ENTITY_ID))
    assert state.state == "70.0"
    assert (state := hass.states.get(HUMIDITY_ENTITY_ID))
    assert state.state == STATE_UNKNOWN

    mock_director_variables(mock_c4_director, {})
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(TEMPERATURE_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE
