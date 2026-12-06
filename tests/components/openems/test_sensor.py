"""Tests for the OpenEMS sensor platform."""

from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from openems_client.model import ChannelKind
from openems_client.testing import FakeConnection
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import openems
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import fake_connection, setup_integration

GRID_POWER = "sensor.fems12345_sum_grid_active_power"
# not a primary channel, so disabled by default
CELL_TEMPERATURE = "sensor.fems12345_ess0_max_cell_temperature"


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


async def _subscribed_channels(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, connection: FakeConnection
) -> list[str]:
    """Return the channels of the last subscription, after the next update of it."""
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    return next(
        request.params["channels"]
        for request in reversed(connection.requests)
        if request.method == "subscribeChannels"
    )


async def test_non_primary_sensor_is_enabled_on_request(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_openems_client: MagicMock,
) -> None:
    """A non-primary sensor is disabled and its channel unsubscribed until enabled."""
    # set up with the frozen time, so that the subscription updates follow it
    await setup_integration(hass, mock_config_entry)
    entity_entry = entity_registry.async_get(CELL_TEMPERATURE)
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(CELL_TEMPERATURE) is None
    connection = fake_connection(mock_openems_client)
    assert "ess0/MaxCellTemperature" not in await _subscribed_channels(
        hass, freezer, connection
    )

    entity_registry.async_update_entity(CELL_TEMPERATURE, disabled_by=None)
    freezer.tick(timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # the reload created a new backend
    connection = fake_connection(mock_openems_client)
    assert "ess0/MaxCellTemperature" in await _subscribed_channels(
        hass, freezer, connection
    )
    connection.push_current_data({"ess0/MaxCellTemperature": 25})
    await hass.async_block_till_done()
    assert hass.states.get(CELL_TEMPERATURE).state == "25"
