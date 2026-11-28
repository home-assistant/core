"""Tests for the OpenEMS sensor platform."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import fake_connection

GRID_POWER = "sensor.fems12345_sum_grid_active_power"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("init_integration")
async def test_state_follows_channel_data(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """Channel data sent by the edge updates the state."""
    connection = fake_connection(mock_openems_client)

    connection.push_current_data({"_sum/GridActivePower": 1500})
    await hass.async_block_till_done()
    assert hass.states.get(GRID_POWER).state == "1500"

    connection.lose_connection()
    await hass.async_block_till_done()
    assert hass.states.get(GRID_POWER).state == STATE_UNAVAILABLE

    connection.push_current_data({"_sum/GridActivePower": 1600})
    await hass.async_block_till_done()
    assert hass.states.get(GRID_POWER).state == "1600"
