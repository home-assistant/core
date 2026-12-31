"""Tests for the VeSync coordinator."""

import asyncio
from datetime import timedelta
import inspect
import time
from unittest.mock import AsyncMock, MagicMock, Mock, patch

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
from homeassistant.components.vesync.coordinator import (
    COMMAND_GRACE_PERIOD,
    MAX_COMMAND_HOLD,
    VeSyncDataCoordinator,
)
from homeassistant.components.vesync.entity import VeSyncBaseEntity
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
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


async def test_command_holds_device_out_of_polling(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device changed from HA is not polled until the grace period ends."""
    held = MagicMock(cid="held", sub_device_no=None, update=AsyncMock())
    other = MagicMock(cid="other", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([held, other])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    with patch.object(coordinator, "async_update_listeners") as listeners_mock:
        coordinator.async_mark_command(held)
    listeners_mock.assert_called_once()
    await coordinator._async_update_data()
    held.update.assert_not_called()
    other.update.assert_called_once()

    freezer.tick(timedelta(seconds=COMMAND_GRACE_PERIOD))
    await coordinator._async_update_data()
    held.update.assert_called_once()
    assert other.update.call_count == 2


async def test_running_poll_does_not_overwrite_command(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
) -> None:
    """Test a command waits for a running poll, so its state is applied last."""
    poll_started = asyncio.Event()
    finish_poll = asyncio.Event()
    device = MagicMock(cid="device", sub_device_no=None)
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([device])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    entity = VeSyncBaseEntity(device, coordinator)

    async def update() -> None:
        poll_started.set()
        await finish_poll.wait()
        device.state.mode = "stale"

    async def command() -> bool:
        device.state.mode = "commanded"
        return True

    device.update = AsyncMock(side_effect=update)

    poll = hass.async_create_task(coordinator._async_update_data())
    await poll_started.wait()
    send = hass.async_create_task(entity._async_send_command(command()))
    await asyncio.sleep(0)
    finish_poll.set()
    await asyncio.gather(poll, send)

    assert device.state.mode == "commanded"
    await coordinator._async_update_data()
    device.update.assert_called_once()


async def test_poll_skips_device_during_command(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a running command neither delays a poll nor counts as a recovery."""
    command_started = asyncio.Event()
    finish_command = asyncio.Event()
    device = MagicMock(cid="device", sub_device_no=None, update=AsyncMock())
    other = MagicMock(cid="other", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([device, other])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    entity = VeSyncBaseEntity(device, coordinator)

    async def command() -> bool:
        command_started.set()
        await finish_command.wait()
        return True

    device.update.side_effect = VeSyncError("offline")
    await coordinator._async_update_data()
    device.update.reset_mock(side_effect=True)

    send = hass.async_create_task(entity._async_send_command(command()))
    await command_started.wait()
    other.update.reset_mock()
    async with asyncio.timeout(1):
        await coordinator._async_update_data()
    other.update.assert_called_once()
    finish_command.set()
    await send

    device.update.assert_not_called()
    assert "is updating again" not in caplog.text


@pytest.mark.parametrize("polled_before", [True, False], ids=["polled", "never_polled"])
async def test_overdue_poll_waits_for_command(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    freezer: FrozenDateTimeFactory,
    polled_before: bool,
) -> None:
    """Test a running command does not make a device miss an overdue poll."""
    command_started = asyncio.Event()
    finish_command = asyncio.Event()
    device = MagicMock(cid="device", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([device])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    entity = VeSyncBaseEntity(device, coordinator)

    async def command() -> bool:
        command_started.set()
        await finish_command.wait()
        return True

    if polled_before:
        await coordinator._async_update_data()
        device.update.reset_mock()
    else:
        # A refresh that skips the device starts the deadline
        async with coordinator.device_lock(device):
            await coordinator._async_update_data()
        device.update.assert_not_called()
    freezer.tick(timedelta(seconds=MAX_COMMAND_HOLD))

    send = hass.async_create_task(entity._async_send_command(command()))
    await command_started.wait()
    poll = hass.async_create_task(coordinator._async_update_data())
    await asyncio.sleep(0)
    device.update.assert_not_called()
    finish_command.set()
    await asyncio.gather(send, poll)

    device.update.assert_called_once()


async def test_cancelled_command_is_closed(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
) -> None:
    """Test a command cancelled while waiting for a poll is closed unsent."""
    device = MagicMock(cid="device", sub_device_no=None)
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    entity = VeSyncBaseEntity(device, coordinator)
    sent = Mock()

    async def send_command() -> bool:
        sent()
        return True

    command = send_command()
    async with coordinator.device_lock(device):
        send = hass.async_create_task(entity._async_send_command(command))
        await asyncio.sleep(0)
        send.cancel()
        with pytest.raises(asyncio.CancelledError):
            await send

    sent.assert_not_called()
    assert inspect.getcoroutinestate(command) == inspect.CORO_CLOSED


async def test_repeated_commands_do_not_stop_polling(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device is polled at least once per maximum hold despite commands."""
    device = MagicMock(cid="device", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([device])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    step = COMMAND_GRACE_PERIOD - 20
    commands = MAX_COMMAND_HOLD // step + 1

    with patch.object(coordinator, "async_update_listeners"):
        for command in range(commands):
            if command:
                freezer.tick(timedelta(seconds=step))
            coordinator.async_mark_command(device)
            await coordinator._async_update_data()
        device.update.assert_not_called()

        # The last command's own grace period has not ended yet
        last_command = (commands - 1) * step
        assert last_command + COMMAND_GRACE_PERIOD > MAX_COMMAND_HOLD
        freezer.tick(timedelta(seconds=MAX_COMMAND_HOLD - last_command))
        coordinator.async_mark_command(device)
        await coordinator._async_update_data()
        device.update.assert_called_once()

        coordinator.async_mark_command(device)
        await coordinator._async_update_data()
        device.update.assert_called_once()


async def test_update_fails_only_when_every_device_fails(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
) -> None:
    """Test a full cloud outage raises UpdateFailed but one failing device does not."""
    first = MagicMock(cid="first", sub_device_no=None, update=AsyncMock())
    second = MagicMock(cid="second", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([first, second])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    first.update.side_effect = VeSyncError("offline")
    await coordinator._async_update_data()

    second.update.side_effect = VeSyncError("offline")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


@pytest.mark.parametrize(
    "first_error",
    [None, VeSyncError("offline"), RuntimeError("bug")],
    ids=["other_ok", "other_offline", "other_unexpected"],
)
async def test_login_error_from_one_device_fails_auth(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    first_error: Exception | None,
) -> None:
    """Test a login error from any device raises an auth failure."""
    first = MagicMock(
        cid="first", sub_device_no=None, update=AsyncMock(side_effect=first_error)
    )
    second = MagicMock(
        cid="second",
        sub_device_no=None,
        update=AsyncMock(side_effect=VeSyncLoginError("Login failed")),
    )
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([first, second])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_failing_device_logged_once(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing device is logged when it fails and when it recovers."""
    device = MagicMock(cid="device", sub_device_no=None, update=AsyncMock())
    device.device_name = "Purifier"
    other = MagicMock(cid="other", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([device, other])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    device.update.side_effect = VeSyncError("offline")
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    assert caplog.text.count("Could not update device Purifier: offline") == 1

    device.update.side_effect = None
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    assert caplog.text.count("Device Purifier is updating again") == 1


async def test_unexpected_device_error_fails_update(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
) -> None:
    """Test an error other than VeSyncError from one device is not swallowed."""
    failing = MagicMock(
        cid="failing",
        sub_device_no=None,
        update=AsyncMock(side_effect=RuntimeError("bug")),
    )
    other = MagicMock(cid="other", sub_device_no=None, update=AsyncMock())
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([failing, other])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    with pytest.raises(RuntimeError, match="bug"):
        await coordinator._async_update_data()


async def test_update_does_not_fail_while_a_device_is_held(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
) -> None:
    """Test a failing poll does not mark a held device unavailable."""
    held = MagicMock(cid="held", sub_device_no=None, update=AsyncMock())
    other = MagicMock(
        cid="other",
        sub_device_no=None,
        update=AsyncMock(side_effect=VeSyncError("offline")),
    )
    manager = MagicMock()
    manager.devices.__iter__.side_effect = lambda: iter([held, other])
    manager.devices.outlets = []
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    with patch.object(coordinator, "async_update_listeners"):
        coordinator.async_mark_command(held)
    await coordinator._async_update_data()

    held.update.assert_not_called()
    other.update.assert_called_once()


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
    outlet: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test VeSync errors are surfaced as update failures."""
    outlet.update = AsyncMock(side_effect=VeSyncError("API failure"))
    manager.devices.outlets.append(outlet)
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    coordinator.async_add_listener(lambda: None)

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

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

    # Device poll errors are only logged, so update_energy is what can raise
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
