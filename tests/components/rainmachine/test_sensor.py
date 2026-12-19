"""Test RainMachine sensors."""

from datetime import UTC, datetime, timedelta
import logging
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from regenmaschine.errors import RainMachineError, UnknownAPICallError
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

COMPLETION = "sensor.12345_watering_queue_completion_time"
ZONE = "switch.12345_landscaping"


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


async def _setup_queue(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the platforms that consume the watering queue."""
    with patch(
        "homeassistant.components.rainmachine.PLATFORMS",
        [Platform.SENSOR, Platform.SWITCH],
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_watering_queue(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: AsyncMock
) -> None:
    """Test completion time and zone attributes for running and queued zones."""
    controller.watering.queue.return_value = [
        {"zid": 1, "running": True, "remaining": 30, "machineDuration": 90},
        {"zid": 2, "running": False, "remaining": -1},
        {"zid": 2, "running": False},
        {"zid": 2, "running": False, "remaining": 0, "machineDuration": 120},
    ]
    with patch(
        "homeassistant.components.rainmachine.sensor.utcnow",
        return_value=datetime(2026, 1, 1, tzinfo=UTC),
    ):
        await _setup_queue(hass, config_entry)

    completion = hass.states.get(COMPLETION)
    assert completion.state == "2026-01-01T00:02:30+00:00"
    assert [entry["zone_id"] for entry in completion.attributes["queue"]] == [1, 2]
    running = hass.states.get(ZONE)
    assert running.attributes["status"] == "Running"
    assert running.attributes["remaining"] == 30
    assert running.attributes["queue_position"] == 1
    queued = hass.states.get("switch.12345_flower_box")
    assert queued.attributes["status"] == "Queued"
    assert queued.attributes["remaining"] == 120
    assert queued.attributes["queue_position"] == 4


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_unsupported_queue(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: AsyncMock
) -> None:
    """An unsupported queue is skipped on subsequent polls."""
    controller.watering.queue.side_effect = UnknownAPICallError
    await _setup_queue(hass, config_entry)
    assert hass.states.get(COMPLETION) is None
    assert hass.states.get(ZONE).state == STATE_OFF

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    assert controller.zones.all.await_count == 2
    controller.watering.queue.assert_awaited_once_with()


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
@pytest.mark.parametrize("error", [KeyError, RainMachineError, TimeoutError])
async def test_queue_recovery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    error: type[Exception],
) -> None:
    """Retry transient failures and update switches when only the queue changes."""
    controller.watering.queue.side_effect = [
        error(),
        [{"zid": 1, "running": True, "remaining": 30, "pid": 3}],
    ]
    await _setup_queue(hass, config_entry)
    assert hass.states.get(COMPLETION).state == STATE_UNAVAILABLE
    assert hass.states.get(ZONE).state == STATE_OFF

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    assert hass.states.get(COMPLETION).attributes["queue"] == [
        {"zone_id": 1, "program_id": 3, "running": True, "remaining": 30}
    ]
    zone = hass.states.get(ZONE)
    assert zone.state == STATE_ON
    assert zone.attributes["program_id"] == 3
    assert zone.attributes["remaining"] == 30


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_stopped_queue_entries(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: AsyncMock
) -> None:
    """Exclude cancelled runs even when the controller retains their user duration."""
    stopped = {
        "zid": 1,
        "running": False,
        "remaining": 0,
        "machineDuration": 0,
        "userDuration": 90,
    }
    controller.watering.queue.return_value = [
        stopped,
        {"zid": 2, "running": False, "remaining": 0, "machineDuration": 120},
    ]
    await _setup_queue(hass, config_entry)
    assert hass.states.get(COMPLETION).attributes["queue"] == [
        {"zone_id": 2, "program_id": None, "running": False, "remaining": 120}
    ]

    controller.watering.queue.return_value = [stopped]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    completion = hass.states.get(COMPLETION)
    assert completion.state == STATE_UNKNOWN
    assert completion.attributes["queue"] == []
