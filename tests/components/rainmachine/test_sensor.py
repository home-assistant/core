"""Test RainMachine sensors."""

from datetime import timedelta
import logging
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from regenmaschine.errors import RainMachineError, UnknownAPICallError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.rainmachine.const import CONF_USE_APP_RUN_TIMES
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

COMPLETION = "sensor.12345_watering_queue_completion_time"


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


async def test_missing_water_sense_metadata(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    client: AsyncMock,
    controller: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Skip unavailable WaterSense sensors without losing other zone sensors."""
    zones = controller.zones.all.return_value.copy()
    zones[1] = zones[1].copy()
    del zones[1]["waterSense"]
    zones[2] = {**zones[2], "waterSense": {"area": 92.9}}
    controller.zones.all.return_value = zones

    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.SENSOR]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert entity_registry.async_get("sensor.12345_landscaping_status") is not None
    assert entity_registry.async_get("sensor.12345_flower_box_status") is not None
    assert entity_registry.async_get("sensor.12345_flower_box_area") is not None
    for entity_id in (
        "sensor.12345_landscaping_area",
        "sensor.12345_landscaping_field_capacity",
        "sensor.12345_landscaping_precipitation_rate",
        "sensor.12345_flower_box_field_capacity",
        "sensor.12345_flower_box_precipitation_rate",
    ):
        assert entity_registry.async_get(entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zone_metadata_updates(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    freezer: FrozenDateTimeFactory,
    client: AsyncMock,
) -> None:
    """Update per-zone sensors with new values from the coordinator."""
    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.SENSOR]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    zones = controller.zones.all.return_value.copy()
    zones[1] = {
        **zones[1],
        "soil": 1,
        "state": 2,
        "waterSense": {**zones[1]["waterSense"], "fieldCapacity": 0.12345},
    }
    controller.zones.all.return_value = zones
    freezer.tick(timedelta(seconds=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.12345_landscaping_soil_type").state == "clay_loam"
    assert hass.states.get("sensor.12345_landscaping_field_capacity").state == "0.12345"
    status = hass.states.get("sensor.12345_landscaping_status")
    assert status is not None
    assert status.state == "queued"
    assert "state_class" not in status.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_app_zone_run_time_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    freezer: FrozenDateTimeFactory,
    client: AsyncMock,
) -> None:
    """Expose and refresh the app-configured zone run time."""
    hass.config_entries.async_update_entry(
        config_entry,
        options={**config_entry.options, CONF_USE_APP_RUN_TIMES: True},
    )
    provision_data = controller.provisioning.settings.return_value
    controller.provisioning.settings.return_value = {
        **provision_data,
        "system": {**provision_data["system"], "zoneDuration": [300]},
    }
    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.SENSOR]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = "sensor.12345_landscaping_run_time_from_app"
    flower_box = "sensor.12345_flower_box_run_time_from_app"
    assert hass.states.get(entity_id).state == "300"
    assert hass.states.get(flower_box).state == STATE_UNKNOWN

    controller.provisioning.settings.return_value = {
        **provision_data,
        "system": {**provision_data["system"], "zoneDuration": [120, 180]},
    }
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "120"
    assert hass.states.get(flower_box).state == "180"

    controller.provisioning.settings.return_value = {
        **provision_data,
        "system": {**provision_data["system"], "zoneDuration": [0]},
    }
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "0"
    assert hass.states.get(flower_box).state == STATE_UNKNOWN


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
    """Set up the watering queue sensor."""
    with patch(
        "homeassistant.components.rainmachine.PLATFORMS",
        [Platform.SENSOR],
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_watering_queue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test completion time for running and queued zones."""
    freezer.move_to("2026-01-01T00:00:00+00:00")
    controller.watering.queue.return_value = [
        {"zid": 1, "running": True, "remaining": 30, "machineDuration": 90},
        {"zid": 2, "running": False, "remaining": -1},
        {"zid": 2, "running": False},
        {"zid": 2, "running": False, "remaining": 0, "machineDuration": 120},
    ]
    await _setup_queue(hass, config_entry)

    completion = hass.states.get(COMPLETION)
    assert completion.state == "2026-01-01T00:02:30+00:00"
    assert [entry["zone_id"] for entry in completion.attributes["queue"]] == [1, 2]


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_unsupported_queue(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: AsyncMock
) -> None:
    """An unsupported queue is skipped on subsequent polls."""
    controller.watering.queue.side_effect = UnknownAPICallError
    await _setup_queue(hass, config_entry)
    assert hass.states.get(COMPLETION) is None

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
    """Restore the completion sensor after a transient queue failure."""
    controller.watering.queue.side_effect = [
        error(),
        [{"zid": 1, "running": True, "remaining": 30, "pid": 3}],
    ]
    await _setup_queue(hass, config_entry)
    assert hass.states.get(COMPLETION).state == STATE_UNAVAILABLE

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    assert hass.states.get(COMPLETION).attributes["queue"] == [
        {"zone_id": 1, "program_id": 3, "running": True, "remaining": 30}
    ]


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_stopped_queue_entries(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Exclude cancelled runs even when the controller retains their user duration."""
    freezer.move_to("2026-01-01T00:00:00+00:00")
    stopped = {
        "zid": 1,
        "running": False,
        "remaining": 0,
        "machineDuration": 0,
        "userDuration": 90,
    }
    controller.watering.queue.return_value = [
        stopped,
        {"zid": 2, "pid": 1, "running": True, "remaining": 30},
    ]
    await _setup_queue(hass, config_entry)
    completion = hass.states.get(COMPLETION)
    assert completion.state == "2026-01-01T00:00:30+00:00"
    assert completion.attributes["queue"] == [
        {"zone_id": 2, "program_id": 1, "running": True, "remaining": 30}
    ]

    controller.watering.queue.return_value = [stopped]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    completion = hass.states.get(COMPLETION)
    assert completion.state == STATE_UNKNOWN
    assert completion.attributes["queue"] == []


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(("state", "expected"), [(1, "running"), (2, "queued")])
async def test_cancel_zone_status(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    state: int,
    expected: str,
) -> None:
    """A queue cancellation overrides an unchanged zone state."""
    zones = controller.zones.all.return_value
    controller.zones.all.return_value = {**zones, 1: {**zones[1], "state": state}}
    run = {
        "zid": 1,
        "manual": True,
        "running": state == 1,
        "userDuration": 90,
        "machineDuration": 90,
        "remaining": 60 if state == 1 else 0,
    }
    controller.watering.queue.return_value = [run]
    await _setup_queue(hass, config_entry)
    entity_id = "sensor.12345_landscaping_status"
    assert hass.states.get(entity_id).state == expected

    controller.watering.queue.return_value = [
        {**run, "running": False, "machineDuration": 0, "remaining": 0}
    ]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "not_running"
