"""Test Zamg sensors."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.components.zamg.const import DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    UnitOfPressure,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import TEST_STATION_ID


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("pressure", "980.1"),
        ("pressure_sealevel", "1015.2"),
    ],
)
async def test_pressure_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    key: str,
    value: str,
) -> None:
    """Test the station and sea level pressure sensors are atmospheric pressure."""
    mock_zamg_coordinator.update.return_value = {
        TEST_STATION_ID: {
            "P": {"data": 980.1},
            "PRED": {"data": 1015.2},
        }
    }
    mock_zamg_coordinator.last_update = None
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{TEST_STATION_ID}_{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == value
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ATMOSPHERIC_PRESSURE
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfPressure.HPA
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT
