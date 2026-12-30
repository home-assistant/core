"""Tests for the Rehlko sensors."""

from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.rehlko.const import DOMAIN
from homeassistant.components.rehlko.coordinator import SCAN_INTERVAL_MINUTES
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.fixture(name="platform_sensor", autouse=True)
async def platform_sensor_fixture():
    """Patch Rehlko to only load Sensor platform."""
    with patch("homeassistant.components.rehlko.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    rehlko_config_entry: MockConfigEntry,
    load_rehlko_config_entry: None,
) -> None:
    """Test the Rehlko sensors."""
    await snapshot_platform(
        hass, entity_registry, snapshot, rehlko_config_entry.entry_id
    )


@pytest.mark.parametrize(
    ("mac_address", "expected_connections"),
    [
        pytest.param(
            "91:E1:20:63:10:00",
            {(dr.CONNECTION_NETWORK_MAC, "91:e1:20:63:10:00")},
            id="valid",
        ),
        pytest.param(None, set(), id="none"),
        pytest.param("", set(), id="empty"),
    ],
)
async def test_device_mac_address(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    homes: list[dict[str, Any]],
    mock_rehlko: AsyncMock,
    rehlko_config_entry: MockConfigEntry,
    mac_address: str | None,
    expected_connections: set[tuple[str, str]],
) -> None:
    """Test the device connections for valid and missing MAC addresses."""
    homes[0]["devices"][0]["macAddress"] = mac_address
    rehlko_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(rehlko_config_entry.entry_id)
    await hass.async_block_till_done()

    assert rehlko_config_entry.state is ConfigEntryState.LOADED
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{rehlko_config_entry.unique_id}_12345"),
        rehlko_config_entry.entry_id,
    )
    assert device
    assert device.connections == expected_connections


async def test_sensor_availability_device_disconnect(
    hass: HomeAssistant,
    generator: dict[str, Any],
    mock_rehlko: AsyncMock,
    load_rehlko_config_entry: None,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Rehlko sensor availability when device is disconnected."""
    state = hass.states.get("sensor.generator_1_battery_voltage")
    assert state
    assert state.state == "13.9"

    generator["device"]["isConnected"] = False

    # Move time to next update
    freezer.tick(SCAN_INTERVAL_MINUTES)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.generator_1_battery_voltage")
    assert state
    assert state.state == STATE_UNAVAILABLE


async def test_sensor_availability_poll_failure(
    hass: HomeAssistant,
    mock_rehlko: AsyncMock,
    load_rehlko_config_entry: None,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Rehlko sensor availability when cloud poll fails."""
    state = hass.states.get("sensor.generator_1_battery_voltage")
    assert state
    assert state.state == "13.9"

    mock_rehlko.get_generator_data.side_effect = Exception("Test exception")

    # Move time to next update
    freezer.tick(SCAN_INTERVAL_MINUTES)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.generator_1_battery_voltage")
    assert state
    assert state.state == STATE_UNAVAILABLE
