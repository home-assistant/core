"""Tests for the OpenEMS sensor platform."""

import json
from pathlib import Path
from unittest.mock import MagicMock

from openems_client.model import ChannelKind
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import openems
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


@pytest.mark.usefixtures("init_integration")
async def test_enum_options_are_translated(mock_openems_client: MagicMock) -> None:
    """Every option of the enum sensors has a translated state."""
    strings = json.loads(
        (Path(openems.__file__).parent / "strings.json").read_text(encoding="utf-8")
    )
    sensors = strings["entity"]["sensor"]
    for component in mock_openems_client.backend.the_edge.components.values():
        for channel in component.channels_of(ChannelKind.ENUM_SENSOR):
            missing = set(channel.option_keys) - set(sensors[channel.key]["state"])
            assert not missing, (channel.unique_id, missing)
