"""Tests for the VeSync coordinator."""

from datetime import timedelta
import time
from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pyvesync import VeSync
from pyvesync.utils.errors import VeSyncError, VeSyncLoginError

from homeassistant.components.vesync.const import (
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_DEVICES,
    UPDATE_INTERVAL_ENERGY,
    UPDATE_INTERVAL_FIRMWARE,
)
from homeassistant.components.vesync.coordinator import VeSyncDataCoordinator
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed

from .common import mock_devices_response, mock_firmware


async def test_should_update_energy(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test energy data is only refreshed once per interval."""
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    # Nothing fetched yet
    assert coordinator.should_update_energy()

    coordinator.update_time = time.time()
    assert not coordinator.should_update_energy()

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_ENERGY - 1))
    assert not coordinator.should_update_energy()

    freezer.tick(timedelta(seconds=1))
    assert coordinator.should_update_energy()


async def test_firmware_checked_once_per_interval(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test firmware is checked at setup and then once per interval."""
    manager.check_firmware = AsyncMock()
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    config_entry.runtime_data.async_add_listener(lambda: None)
    assert manager.check_firmware.call_count == 1

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert manager.check_firmware.call_count == 1

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_FIRMWARE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert manager.check_firmware.call_count == 2


async def test_update_failed_on_vesync_error(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test VeSync errors are surfaced as update failures."""
    manager.update_all_devices = AsyncMock(side_effect=VeSyncError("API failure"))
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    coordinator.async_add_listener(lambda: None)

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "update_failed"


async def test_reauth_started_on_login_error(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    outlet: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a login error while polling starts a reauth flow."""
    manager.devices.outlets.append(outlet)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # update_all_devices logs device errors, so update_energy is what can raise
    outlet.update_energy = AsyncMock(side_effect=VeSyncLoginError("Login failed"))

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_ENERGY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_devices_come_back_after_an_empty_device_list(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an empty device list reloads the entry and the device comes back."""
    mock_devices_response(aioclient_mock, "Air Purifier 200s")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = "fan.air_purifier_200s"
    assert hass.states.get(entity_id).state == STATE_ON

    # The cloud returns an empty device list once
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        "https://smartapi.vesync.com/cloud/v1/deviceManaged/devices",
        json={
            "traceId": "1",
            "code": 0,
            "msg": None,
            "module": None,
            "stacktrace": None,
            "result": {"total": 0, "pageSize": 0, "pageNo": 1, "list": []},
        },
    )
    mock_firmware(aioclient_mock)
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entry was reloaded; the device is kept, its entity is unavailable
    assert config_entry.state is ConfigEntryState.LOADED
    assert dr.async_entries_for_config_entry(device_registry, config_entry.entry_id)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert "reloading the entry" in caplog.text
    assert "no longer empty" not in caplog.text

    # The device is back on the next check and its entity works again
    aioclient_mock.clear_requests()
    mock_devices_response(aioclient_mock, "Air Purifier 200s")
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_ON
    # The entity runs on the new device object, no duplicate was rejected
    assert "does not generate unique IDs" not in caplog.text
    assert "no longer empty" in caplog.text
