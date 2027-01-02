"""Test the Tesla Fleet binary sensor platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.exceptions import VehicleOffline

from homeassistant.components.tesla_fleet.coordinator import VEHICLE_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import assert_entities, assert_entities_alt, setup_platform
from .const import VEHICLE_DATA, VEHICLE_DATA_ALT


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_binary_sensor(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the binary sensor entities are correct."""

    await setup_platform(hass, normal_config_entry, [Platform.BINARY_SENSOR])
    assert_entities(hass, normal_config_entry.entry_id, entity_registry, snapshot)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_binary_sensor_refresh(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    freezer: FrozenDateTimeFactory,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the binary sensor entities are correct."""

    await setup_platform(hass, normal_config_entry, [Platform.BINARY_SENSOR])

    # Refresh
    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert_entities_alt(hass, normal_config_entry.entry_id, entity_registry, snapshot)


async def test_binary_sensor_offline(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that a binary sensor restores persisted data when the vehicle is offline."""

    await setup_platform(hass, normal_config_entry, [Platform.BINARY_SENSOR])
    assert hass.states.get("binary_sensor.test_charge_cable").state == STATE_ON

    mock_vehicle_data.side_effect = VehicleOffline
    with patch(
        "homeassistant.components.tesla_fleet.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        assert await hass.config_entries.async_reload(normal_config_entry.entry_id)

    # The product payload has no charge cable state, so it comes from restored data
    assert hass.states.get("binary_sensor.test_charge_cable").state == STATE_ON


async def test_binary_sensor_charging_state(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    freezer: FrozenDateTimeFactory,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Test charging binary sensor maps known and unknown charging states."""

    await setup_platform(hass, normal_config_entry, [Platform.BINARY_SENSOR])
    assert (state := hass.states.get("binary_sensor.test_charging")) is not None
    assert state.state == STATE_OFF

    charging_data = deepcopy(VEHICLE_DATA)
    charging_data["response"]["charge_state"]["charging_state"] = "Charging"
    mock_vehicle_data.return_value = charging_data
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (state := hass.states.get("binary_sensor.test_charging")) is not None
    assert state.state == STATE_ON

    unknown_data = deepcopy(VEHICLE_DATA)
    unknown_data["response"]["charge_state"]["charging_state"] = "Unexpected"
    mock_vehicle_data.return_value = unknown_data
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (state := hass.states.get("binary_sensor.test_charging")) is not None
    assert state.state == STATE_UNKNOWN
