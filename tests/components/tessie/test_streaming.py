"""Tests for Tessie Fleet Telemetry streaming setup and lock entities."""

import asyncio
from copy import deepcopy
from datetime import timedelta
import logging
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from tesla_fleet_api.exceptions import (
    Forbidden,
    InvalidToken,
    NotFound,
    TeslaFleetError,
)

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.components.tessie.const import STREAM_DISCONNECT_GRACE_PERIOD
from homeassistant.components.tessie.coordinator import TESSIE_SYNC_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .common import TEST_VEHICLE_STATE_ONLINE, setup_platform

LOCK_TELEMETRY_CONFIG = {
    "synced": True,
    "key_paired": True,
    "config": {
        "fields": {
            "Locked": {"interval_seconds": 1},
            "ChargePortLatch": {"interval_seconds": 1},
        }
    },
}


async def test_streaming_locks(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test lock entities hydrated from /state and updated via Fleet Telemetry."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    mock_tessie_stream_start.assert_called_once()

    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None
    assert vehicle.streams_fields("Locked", "ChargePortLatch")

    # Initial state hydrated from startup /state snapshot
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED
    assert hass.states.get("lock.test_charge_cable_lock").state == LockState.LOCKED

    # Push live WebSocket telemetry updates
    vehicle.stream_vehicle.handle_message(
        {
            "data": [
                {"key": "Locked", "value": {"booleanValue": False}},
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchDisengaged"},
                },
            ]
        }
    )
    await hass.async_block_till_done()

    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED
    assert hass.states.get("lock.test_charge_cable_lock").state == LockState.UNLOCKED

    # A stale /state poll does not snap streamed lock state back
    mock_get_state.reset_mock()
    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_awaited_once()
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    # Service calls update optimistically
    with patch("homeassistant.components.tessie.lock.lock") as mock_run:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            {TargetKey.ENTITY_ID: ["lock.test_lock"]},
            blocking=True,
        )
        mock_run.assert_called_once()
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    with patch("homeassistant.components.tessie.lock.unlock") as mock_unlock:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: ["lock.test_lock"]},
            blocking=True,
        )
        mock_unlock.assert_called_once()
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    with patch(
        "homeassistant.components.tessie.lock.open_unlock_charge_port"
    ) as mock_unlock_cable:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: ["lock.test_charge_cable_lock"]},
            blocking=True,
        )
        mock_unlock_cable.assert_called_once()
    assert hass.states.get("lock.test_charge_cable_lock").state == LockState.UNLOCKED

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            {TargetKey.ENTITY_ID: ["lock.test_charge_cable_lock"]},
            blocking=True,
        )


@pytest.mark.parametrize("error", [TeslaFleetError(), TimeoutError()])
async def test_streaming_fallback_on_config_error(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
    error: Exception,
) -> None:
    """Test fallback to polling when fleet_telemetry_config fails."""
    mock_fleet_telemetry_config.side_effect = error

    entry = await setup_platform(hass, [Platform.LOCK])

    mock_tessie_stream_start.assert_not_called()
    assert entry.runtime_data.stream is None
    assert entry.runtime_data.vehicles[0].stream_vehicle is None
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


@pytest.mark.parametrize("error", [InvalidToken(), Forbidden()])
async def test_streaming_error_reauth_handling(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    error: TeslaFleetError,
) -> None:
    """Test reauth triggers on InvalidToken and Forbidden stream errors."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.stream
    assert stream is not None
    assert stream.on_auth_error is not None

    stream.on_auth_error(error)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_streaming_non_auth_error_logged(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test non-auth stream errors are logged without starting reauth."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.stream
    assert stream is not None
    assert stream.on_auth_error is not None

    with caplog.at_level(logging.ERROR):
        stream.on_auth_error(NotFound())
        await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []
    assert "Tessie telemetry stream stopped" in caplog.text


async def test_streaming_closes_on_homeassistant_stop(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test the stream closes when Home Assistant stops."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.stream
    assert stream is not None

    with patch.object(stream, "async_close", new_callable=AsyncMock) as mock_close:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        mock_close.assert_awaited_once()


async def test_streaming_availability_grace_period(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test streaming entities tolerate brief disconnects, log prolonged outages, and wait for fresh state."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Connect, then briefly disconnect and reconnect before grace period expires
    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    vehicle.stream_vehicle._set_connected(False)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD - 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    vehicle.stream_vehicle._set_connected(True)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    # Prolonged disconnect marks entities unavailable and logs once per vehicle
    with caplog.at_level(logging.INFO):
        vehicle.stream_vehicle._set_connected(False)
        freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get("lock.test_lock").state == STATE_UNAVAILABLE
        assert caplog.text.count("is unavailable") == 1

        # Reconnect logs recovery, but entity stays unavailable until /state or telemetry refreshes it
        gate = asyncio.Event()
        unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
        unlocked_state["vehicle_state"]["locked"] = False
        unlocked_state["vehicle_state"]["timestamp"] += 1_000

        async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
            await gate.wait()
            return unlocked_state

        mock_get_state.side_effect = _delayed_state
        vehicle.stream_vehicle._set_connected(True)
        await asyncio.sleep(0)
        assert caplog.text.count("is back online") == 1
        assert hass.states.get("lock.test_lock").state == STATE_UNAVAILABLE

        # Once /state completes, availability and updated state are restored together
        gate.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED


async def test_streaming_rehydrates_on_connect_and_respects_fresher_stream(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test /state rehydration on connect and that fresher live frames are not overwritten."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED
    assert hass.states.get("lock.test_charge_cable_lock").state == LockState.LOCKED

    # State changed while disconnected: rehydration updates both locks on connect
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False
    unlocked_state["charge_state"]["charge_port_latch"] = "Disengaged"
    mock_get_state.return_value = unlocked_state

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED
    assert hass.states.get("lock.test_charge_cable_lock").state == LockState.UNLOCKED

    # Disconnect, then reconnect while /state is still in flight; a live frame
    # arriving after connect must not be overwritten by an older /state response.
    vehicle.stream_vehicle._set_connected(False)
    gate = asyncio.Event()
    stale_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    stale_state["vehicle_state"]["locked"] = False
    stale_state["vehicle_state"]["timestamp"] = int(time.time() * 1000) + 60_000

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return stale_state

    mock_get_state.side_effect = _delayed_state
    vehicle.stream_vehicle._set_connected(True)
    await asyncio.sleep(0)

    vehicle.stream_vehicle.handle_message(
        {"data": [{"key": "Locked", "value": {"booleanValue": True}}]}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_streaming_rehydrate_rejects_stale_cached_snapshot(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test stale cached /state is rejected and retried on the next fresh coordinator poll."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Live unlock arrives just before a brief disconnect
    vehicle.stream_vehicle.handle_message(
        {"data": [{"key": "Locked", "value": {"booleanValue": False}}]}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    # Reconnect receives a cached /state snapshot predating the live unlock
    freezer.tick(timedelta(seconds=1))
    older_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    older_state["vehicle_state"]["locked"] = True
    older_state["vehicle_state"]["timestamp"] = int(time.time() * 1000) - 5_000
    mock_get_state.return_value = older_state

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    # Next coordinator poll delivers a fresher snapshot and completes rehydration
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = True
    newer_state["vehicle_state"]["timestamp"] = int(time.time() * 1000) + 5_000
    mock_get_state.return_value = newer_state

    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_streaming_orders_frames_by_created_at_metadata(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test delayed/resent frames with older createdAt do not overwrite newer state."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Newer frame unlocks the vehicle at T=10s
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    # Delayed/resent frame from T=05s must not overwrite the T=10s unlock
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": "2026-12-23T01:00:05Z",
            "isResend": True,
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    # A /state snapshot from T=15s (newer than T=10s) does rehydrate on connect
    freezer.tick(timedelta(seconds=1))
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = True
    newer_state["vehicle_state"]["timestamp"] = 1798074015000  # 2026-12-23T01:00:15Z
    mock_get_state.return_value = newer_state

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    # Reconnecting with the same unchanged T=15s snapshot completes without scheduling retries
    vehicle.stream_vehicle._set_connected(False)
    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    mock_get_state.reset_mock()
    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_not_awaited()

    # A subsequent reconnect with an older T=12s snapshot does not roll back T=15s
    vehicle.stream_vehicle._set_connected(False)
    stale_after_snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    stale_after_snapshot["vehicle_state"]["locked"] = False
    stale_after_snapshot["vehicle_state"]["timestamp"] = 1798074012000
    mock_get_state.return_value = stale_after_snapshot

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    # An incomplete / asleep snapshot omitting lock fields preserves known lock state
    # and keeps rehydration pending until a complete snapshot arrives
    vehicle.stream_vehicle._set_connected(False)
    mock_get_state.return_value = {"state": "asleep"}

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    # Once a later poll includes the lock field, rehydration applies it and stops retrying
    complete_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    complete_state["vehicle_state"]["locked"] = False
    complete_state["vehicle_state"]["timestamp"] = 1798074020000  # 2026-12-23T01:00:20Z
    mock_get_state.return_value = complete_state
    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED

    mock_get_state.reset_mock()
    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_not_awaited()


async def test_streaming_fallback_on_null_config(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
) -> None:
    """Test fallback to polling when fleet_telemetry_config has config: null."""
    mock_fleet_telemetry_config.return_value = {"synced": True, "config": None}

    entry = await setup_platform(hass, [Platform.LOCK])

    mock_tessie_stream_start.assert_not_called()
    assert entry.runtime_data.stream is None
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_streaming_rehydrate_retries_after_transient_state_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test failed connect rehydration completes on the next successful coordinator poll."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Initial reconnect /state fails transiently
    mock_get_state.side_effect = TeslaFleetError()
    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    # Next coordinator poll succeeds and rehydrates the lock
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False
    mock_get_state.side_effect = None
    mock_get_state.return_value = unlocked_state

    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED


async def test_streaming_disconnect_does_not_cancel_shared_coordinator_refresh(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test disconnecting mid-rehydrate lets the shared refresh finish and discards stale result."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    gate = asyncio.Event()
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return unlocked_state

    mock_get_state.side_effect = _delayed_state
    vehicle.stream_vehicle._set_connected(True)
    await asyncio.sleep(0)

    # Disconnect while /state is still in flight
    vehicle.stream_vehicle._set_connected(False)
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Shared coordinator succeeded, but stale rehydration was discarded
    assert vehicle.data_coordinator.last_update_success is True
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_streaming_unavailable_on_initial_connection_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test streaming entities become unavailable if the initial connection never succeeds."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    await setup_platform(hass, [Platform.LOCK])
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == STATE_UNAVAILABLE


async def test_streaming_coalesces_flapping_reconnect_refreshes(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test rapid reconnect flapping coalesces to at most one follow-up /state refresh."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    mock_get_state.reset_mock()
    gate = asyncio.Event()
    calls = 0

    async def _gated_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            await gate.wait()
        state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
        state["vehicle_state"]["locked"] = calls == 1
        return state

    mock_get_state.side_effect = _gated_state

    # First connect starts the in-flight refresh
    vehicle.stream_vehicle._set_connected(True)
    await asyncio.sleep(0)

    # Flap multiple times while the first refresh is still in flight
    for _ in range(4):
        vehicle.stream_vehicle._set_connected(False)
        vehicle.stream_vehicle._set_connected(True)

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Only the in-flight refresh plus one coalesced follow-up refresh ran
    assert calls == 2
    assert hass.states.get("lock.test_lock").state == LockState.UNLOCKED


async def test_streaming_skips_stream_when_no_supported_fields(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
) -> None:
    """Test no stream is opened when telemetry config only has unused fields."""
    mock_fleet_telemetry_config.return_value = {
        "synced": True,
        "key_paired": True,
        "config": {"fields": {"Soc": {"interval_seconds": 1}}},
    }

    entry = await setup_platform(hass, [Platform.LOCK])

    mock_tessie_stream_start.assert_not_called()
    assert entry.runtime_data.stream is None
    assert entry.runtime_data.vehicles[0].stream_vehicle is None
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_streaming_rehydrate_rejects_snapshot_older_than_startup_state(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test first connect /state older than startup snapshot does not overwrite startup state."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    older_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    older_state["vehicle_state"]["locked"] = False
    older_state["vehicle_state"]["timestamp"] -= 1_000
    mock_get_state.return_value = older_state

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED
