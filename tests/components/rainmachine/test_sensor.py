"""Test RainMachine sensors."""

from datetime import UTC, datetime
import logging
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    client: AsyncMock,
) -> None:
    """Test sensors."""
    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.SENSOR]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_device_info_hw_version_is_string(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that hw_version is a string even when API returns int."""
    with (
        caplog.at_level(logging.WARNING, logger="homeassistant.helpers.frame"),
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.SENSOR]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"), config_entry.entry_id
    )
    assert device_entry
    assert device_entry.hw_version == "3"
    assert "non-string value" not in caplog.text


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_watering_queue(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: AsyncMock
) -> None:
    """Test completion time and zone attributes for running and queued zones."""
    controller.watering.queue.return_value = [
        {"zid": 1, "running": True, "remaining": 30, "machineDuration": 90},
        {"zid": 2, "running": False, "remaining": 0, "machineDuration": 120},
    ]
    with (
        patch(
            "homeassistant.components.rainmachine.PLATFORMS",
            [Platform.SENSOR, Platform.SWITCH],
        ),
        patch(
            "homeassistant.components.rainmachine.sensor.utcnow",
            return_value=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    completion = hass.states.get("sensor.12345_watering_queue_completion_time")
    assert completion.state == "2026-01-01T00:02:30+00:00"
    running = hass.states.get("switch.12345_landscaping")
    assert running.attributes["status"] == "Running"
    assert running.attributes["remaining"] == 30
    assert running.attributes["queue_position"] == 1
    queued = hass.states.get("switch.12345_flower_box")
    assert queued.attributes["status"] == "Queued"
    assert queued.attributes["remaining"] == 120
    assert queued.attributes["queue_position"] == 2
