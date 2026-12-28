"""Tests for Tessie Fleet Telemetry streaming setup and lock entities."""

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import logging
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
from tesla_fleet_api.tessie import TessieStreamVehicle

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.components.tessie.const import STREAM_DISCONNECT_GRACE_PERIOD
from homeassistant.components.tessie.coordinator import TESSIE_SYNC_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .common import (
    TEST_STATE_OF_ALL_VEHICLES,
    TEST_VEHICLE_STATE_ONLINE,
    set_stream_connected,
    setup_platform,
)

DOOR_LOCK = "lock.test_lock"
CABLE_LOCK = "lock.test_charge_cable_lock"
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


async def _advance_poll_interval(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Advance one polling interval and finish any scheduled background reads."""
    freezer.tick(TESSIE_SYNC_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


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

    # Initial state hydrated from startup /state snapshot
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.LOCKED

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

    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    # A stale /state poll does not snap streamed lock state back
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Service calls update optimistically
    with patch("homeassistant.components.tessie.lock.lock") as mock_run:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
        mock_run.assert_called_once()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    with patch("homeassistant.components.tessie.lock.unlock") as mock_unlock:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
        mock_unlock.assert_called_once()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    with patch(
        "homeassistant.components.tessie.lock.open_unlock_charge_port"
    ) as mock_unlock_cable:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [CABLE_LOCK]},
            blocking=True,
        )
        mock_unlock_cable.assert_called_once()
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            {TargetKey.ENTITY_ID: [CABLE_LOCK]},
            blocking=True,
        )


@pytest.mark.parametrize(
    "error", [TeslaFleetError(), TimeoutError(), ValueError("bad json")]
)
async def test_streaming_fallback_on_config_error(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test fallback to polling when fleet_telemetry_config fails."""
    mock_fleet_telemetry_config.side_effect = error

    with caplog.at_level(logging.WARNING):
        await setup_platform(hass, [Platform.LOCK])

    mock_tessie_stream_start.assert_not_called()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED
    assert "Could not fetch Fleet Telemetry config" in caplog.text


async def test_streaming_error_reauth_handling(
    hass: HomeAssistant,
    mock_tessie_stream_start: MagicMock,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test reauth triggers on InvalidToken stream errors."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    stream = mock_tessie_stream_start.call_args.args[0]
    assert stream.on_auth_error is not None

    stream.on_auth_error(InvalidToken())
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


@pytest.mark.parametrize("error", [NotFound(), Forbidden()])
async def test_streaming_non_token_error(
    hass: HomeAssistant,
    mock_tessie_stream_start: MagicMock,
    mock_fleet_telemetry_config: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    error: TeslaFleetError,
) -> None:
    """Test non-token errors do not trigger reauth or log output."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    await setup_platform(hass, [Platform.LOCK])
    stream = mock_tessie_stream_start.call_args.args[0]
    assert stream.on_auth_error is not None

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="homeassistant.components.tessie"):
        stream.on_auth_error(error)
        await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []
    assert not caplog.records


async def test_streaming_closes_on_homeassistant_stop(
    hass: HomeAssistant,
    mock_tessie_stream_start: MagicMock,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test the stream closes when Home Assistant stops."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    await setup_platform(hass, [Platform.LOCK])
    stream = mock_tessie_stream_start.call_args.args[0]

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
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    set_stream_connected(vehicle.stream_vehicle, False)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD - 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    set_stream_connected(vehicle.stream_vehicle, True)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # A prolonged outage of both sources marks entities unavailable.
    with caplog.at_level(logging.INFO):
        mock_get_state.side_effect = TeslaFleetError
        set_stream_connected(vehicle.stream_vehicle, False)
        freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE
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
        set_stream_connected(vehicle.stream_vehicle, True)
        await asyncio.sleep(0)
        assert caplog.text.count("is back online") == 1
        assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE

        vehicle.stream_vehicle.handle_message(
            {
                "createdAt": datetime.fromtimestamp(
                    TEST_VEHICLE_STATE_ONLINE["vehicle_state"]["timestamp"] / 1000, UTC
                ).isoformat(),
                "isResend": True,
                "data": [{"key": "Locked", "value": {"booleanValue": True}}],
            }
        )
        assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE

        # Once /state completes, availability and updated state are restored together
        gate.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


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
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.LOCKED

    # State changed while disconnected: rehydration updates both locks on connect
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False
    unlocked_state["charge_state"]["charge_port_latch"] = "Disengaged"
    mock_get_state.return_value = unlocked_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    # Disconnect, then reconnect while /state is still in flight; a live frame
    # arriving after connect must not be overwritten by an older /state response.
    set_stream_connected(vehicle.stream_vehicle, False)
    gate = asyncio.Event()
    stale_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    stale_state["vehicle_state"]["locked"] = False
    stale_state["vehicle_state"]["timestamp"] = int(
        datetime(2026, 12, 23, 1, 0, 5, tzinfo=UTC).timestamp() * 1000
    )

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return stale_state

    mock_get_state.side_effect = _delayed_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.sleep(0)

    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


@pytest.mark.parametrize(
    "snapshot_timestamp",
    [
        pytest.param(
            int(datetime(2026, 12, 23, 1, 0, 5, tzinfo=UTC).timestamp() * 1000),
            id="older",
        ),
        pytest.param(None, id="undated"),
    ],
)
async def test_streaming_rehydrate_rejects_stale_cached_snapshot(
    snapshot_timestamp: int | None,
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

    base = datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC)

    # Live unlock arrives just before a brief disconnect
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": base.isoformat().replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Neither an older timestamp nor a missing one can supersede the live unlock.
    freezer.tick(timedelta(seconds=1))
    older_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    older_state["vehicle_state"]["locked"] = True
    older_state["vehicle_state"]["timestamp"] = snapshot_timestamp
    mock_get_state.return_value = older_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Next coordinator poll delivers a fresher snapshot and completes rehydration
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = True
    newer_state["vehicle_state"]["timestamp"] = int(
        (base + timedelta(seconds=5)).timestamp() * 1000
    )
    mock_get_state.return_value = newer_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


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

    base = datetime(2026, 12, 23, 1, 0, 0, tzinfo=UTC)

    # Newer frame unlocks the vehicle at T=10s
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": (base + timedelta(seconds=10))
            .isoformat()
            .replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Delayed/resent frame from T=05s must not overwrite the T=10s unlock
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": (base + timedelta(seconds=5))
            .isoformat()
            .replace("+00:00", "Z"),
            "isResend": True,
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # A /state snapshot from T=15s (newer than T=10s) does rehydrate on connect
    freezer.tick(timedelta(seconds=1))
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = True
    newer_state["vehicle_state"]["timestamp"] = int(
        (base + timedelta(seconds=15)).timestamp() * 1000
    )
    mock_get_state.return_value = newer_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # Reconnecting with the same unchanged T=15s snapshot completes without scheduling retries
    set_stream_connected(vehicle.stream_vehicle, False)
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()

    # A subsequent reconnect with an older T=12s snapshot does not roll back T=15s
    set_stream_connected(vehicle.stream_vehicle, False)
    stale_after_snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    stale_after_snapshot["vehicle_state"]["locked"] = False
    stale_after_snapshot["vehicle_state"]["timestamp"] = int(
        (base + timedelta(seconds=12)).timestamp() * 1000
    )
    mock_get_state.return_value = stale_after_snapshot

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # An incomplete / asleep snapshot omitting lock fields preserves known lock state
    # and keeps rehydration pending until a complete snapshot arrives
    set_stream_connected(vehicle.stream_vehicle, False)
    mock_get_state.return_value = {"state": "asleep"}

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # Once a later poll includes the lock field, rehydration applies it and stops retrying
    complete_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    complete_state["vehicle_state"]["locked"] = False
    complete_state["vehicle_state"]["timestamp"] = int(
        (base + timedelta(seconds=20)).timestamp() * 1000
    )
    mock_get_state.return_value = complete_state
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"synced": True, "config": None}, id="null-config"),
        pytest.param(
            {
                "synced": True,
                "key_paired": True,
                "config": {"fields": {"WheelType": {"interval_seconds": 600}}},
            },
            id="unsupported-field",
        ),
        pytest.param({**LOCK_TELEMETRY_CONFIG, "key_paired": False}, id="unpaired-key"),
    ],
)
async def test_streaming_fallback_on_unsupported_config(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
    config: dict[str, Any],
) -> None:
    """Keep polling when the vehicle has no usable telemetry configuration."""
    mock_fleet_telemetry_config.return_value = config
    await setup_platform(hass, [Platform.LOCK])
    mock_tessie_stream_start.assert_not_called()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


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
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # Next coordinator poll succeeds and rehydrates the lock
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False
    mock_get_state.side_effect = None
    mock_get_state.return_value = unlocked_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def test_streaming_disconnect_does_not_cancel_shared_coordinator_refresh(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test disconnecting mid-rehydrate lets the shared refresh finish and discards stale result."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    user_present = "binary_sensor.test_user_present"
    assert hass.states.get(user_present).state == STATE_OFF
    gate = asyncio.Event()
    started = asyncio.Event()
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False
    unlocked_state["vehicle_state"]["is_user_present"] = True

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.set()
        await gate.wait()
        return unlocked_state

    mock_get_state.side_effect = _delayed_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.wait_for(started.wait(), timeout=2)

    # Disconnect while /state is still in flight
    set_stream_connected(vehicle.stream_vehicle, False)
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Shared coordinator succeeded, but stale rehydration was discarded
    assert hass.states.get(user_present).state == STATE_ON
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_polling_on_initial_connection_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test locks share the vehicle poll when the stream never connects."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    await setup_platform(hass, [Platform.LOCK])
    unlocked = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked["vehicle_state"]["locked"] = False
    unlocked["charge_state"]["charge_port_latch"] = "Disengaged"
    mock_get_state.return_value = unlocked

    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    freezer.tick(
        timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD - TESSIE_SYNC_INTERVAL)
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    for result, expected in (
        (TeslaFleetError(), STATE_UNAVAILABLE),
        (TEST_VEHICLE_STATE_ONLINE, LockState.LOCKED),
    ):
        mock_get_state.reset_mock()
        mock_get_state.side_effect = [result]
        freezer.tick(TESSIE_SYNC_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        mock_get_state.assert_awaited_once_with(use_cache=True)
        assert hass.states.get(DOOR_LOCK).state == expected
        assert hass.states.get(CABLE_LOCK).state == expected


async def test_streaming_polling_during_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test polling respects the last telemetry and stops driving locks on reconnect."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    live = datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC)
    stream.handle_message(
        {
            "createdAt": live.isoformat(),
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    set_stream_connected(stream, False)
    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["charge_state"]["charge_port_latch"] = "Disengaged"
    snapshot["vehicle_state"]["timestamp"] = int(live.timestamp() * 1000) - 1000
    mock_get_state.return_value = snapshot

    # The cable can use its own section even when the door snapshot is stale.
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE

    # A tie keeps the live value. Only a newer reading can change it.
    for expected in (LockState.UNLOCKED, LockState.LOCKED):
        snapshot["vehicle_state"]["timestamp"] += 1000
        freezer.tick(TESSIE_SYNC_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(DOOR_LOCK).state == expected

    with patch("homeassistant.components.tessie.lock.unlock"):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # An unchanged cache is not evidence that a successful unlock failed.
    freezer.tick(STREAM_DISCONNECT_GRACE_PERIOD * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # An incomplete poll cannot contradict a successful command.
    mock_get_state.return_value = {"charge_state": snapshot["charge_state"]}
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    mock_get_state.return_value = snapshot
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    stream.handle_message(
        {
            "createdAt": (live + timedelta(seconds=2)).isoformat(),
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # Routine polls for other entities no longer drive the lock.
    mock_get_state.reset_mock()
    snapshot["vehicle_state"]["timestamp"] += 2000
    snapshot["vehicle_state"]["locked"] = False
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_manual_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test manual updates request cached state and respect newer live values."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    async def _refresh(entity_id: str) -> None:
        await hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["locked"] = False
    snapshot["charge_state"]["charge_port_latch"] = "Disengaged"
    mock_get_state.return_value = snapshot
    mock_get_state.reset_mock()
    await _refresh(DOOR_LOCK)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Two requests during the cooldown share the next read.
    await _refresh(CABLE_LOCK)
    await _refresh(DOOR_LOCK)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    stream.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED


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
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.sleep(0)

    # Flap multiple times while the first refresh is still in flight
    for _ in range(4):
        set_stream_connected(vehicle.stream_vehicle, False)
        set_stream_connected(vehicle.stream_vehicle, True)

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Only the in-flight refresh plus one coalesced follow-up refresh ran
    assert calls == 2
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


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
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    older_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    older_state["vehicle_state"]["locked"] = False
    older_state["vehicle_state"]["timestamp"] -= 1_000
    mock_get_state.return_value = older_state

    mock_get_state.reset_mock()
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_awaited_once()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_lock_skips_optimistic_write_on_mid_command_telemetry(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test optimistic lock write does not overwrite telemetry received during command."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    gate = asyncio.Event()

    async def _slow_lock(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return {"result": True}

    with patch("homeassistant.components.tessie.lock.lock", side_effect=_slow_lock):
        task = hass.async_create_task(
            hass.services.async_call(
                LOCK_DOMAIN,
                LockService.LOCK,
                {TargetKey.ENTITY_ID: [DOOR_LOCK]},
                blocking=True,
            )
        )
        await asyncio.sleep(0)

        # Car locks and is then unlocked while HTTP command is still in flight
        vehicle.stream_vehicle.handle_message(
            {
                "createdAt": "2026-12-23T01:00:10Z",
                "data": [{"key": "Locked", "value": {"booleanValue": True}}],
            }
        )
        vehicle.stream_vehicle.handle_message(
            {
                "createdAt": "2026-12-23T01:00:12Z",
                "data": [{"key": "Locked", "value": {"booleanValue": False}}],
            }
        )
        assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

        gate.set()
        await task

    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def _refresh_door_lock(hass: HomeAssistant, _stream: TessieStreamVehicle) -> None:
    """Request a cached reading through the entity update service."""
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: DOOR_LOCK},
        blocking=True,
    )


async def _reconnect_stream(hass: HomeAssistant, stream: TessieStreamVehicle) -> None:
    """Reconnect and wait for the vehicle snapshot."""
    set_stream_connected(stream, False)
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("result", "error"),
    [
        pytest.param({"result": False}, HomeAssistantError, id="rejected"),
        pytest.param(asyncio.CancelledError(), asyncio.CancelledError, id="cancelled"),
    ],
)
@pytest.mark.parametrize(
    "recover",
    [
        pytest.param(_refresh_door_lock, id="manual"),
        pytest.param(_reconnect_stream, id="reconnect"),
    ],
)
async def test_failed_command_preserves_lock_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    result: dict[str, bool] | asyncio.CancelledError,
    error: type[BaseException],
    recover: Callable[[HomeAssistant, TessieStreamVehicle], Awaitable[None]],
) -> None:
    """A failed lock command must not hide a poll newer than the last unlock."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    target = {TargetKey.ENTITY_ID: DOOR_LOCK}
    with patch(
        "homeassistant.components.tessie.lock.unlock", return_value={"result": True}
    ):
        await hass.services.async_call(
            LOCK_DOMAIN, LockService.UNLOCK, target, blocking=True
        )

    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["timestamp"] += 5_000
    mock_get_state.return_value = snapshot
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.is_state(DOOR_LOCK, LockState.UNLOCKED)

    with (
        patch("homeassistant.components.tessie.lock.lock", side_effect=[result]),
        pytest.raises(error),
    ):
        await hass.services.async_call(
            LOCK_DOMAIN, LockService.LOCK, target, blocking=True
        )

    mock_get_state.reset_mock()
    await recover(hass, stream)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.is_state(DOOR_LOCK, LockState.LOCKED)


async def test_streaming_lock_ignores_frame_older_than_pre_command_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """A delayed frame older than the latest poll cannot suppress a lock command."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["timestamp"] += 10_000
    mock_get_state.return_value = snapshot
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)

    async def _lock(**kwargs: Any) -> dict[str, bool]:
        created_at = datetime.fromtimestamp(
            (snapshot["vehicle_state"]["timestamp"] - 5_000) / 1000, tz=UTC
        )
        stream.handle_message(
            {
                "createdAt": created_at.isoformat(),
                "data": [{"key": "Locked", "value": {"booleanValue": False}}],
            }
        )
        return {"result": True}

    with patch("homeassistant.components.tessie.lock.lock", side_effect=_lock) as lock:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
    lock.assert_awaited_once()
    assert hass.states.is_state(DOOR_LOCK, LockState.LOCKED)


async def test_streaming_restores_availability_on_equal_timestamp_reconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test prolonged outage followed by equal-timestamp /state restores availability."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    t10 = datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC)
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": t10.isoformat().replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Outage longer than grace period marks lock unavailable
    set_stream_connected(vehicle.stream_vehicle, False)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE

    # Reconnect returns cached /state at the exact same timestamp T=10
    same_ts_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    same_ts_state["vehicle_state"]["locked"] = False
    same_ts_state["vehicle_state"]["timestamp"] = int(t10.timestamp() * 1000)
    mock_get_state.return_value = same_ts_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Rehydration completed cleanly without keeping retry listeners active
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


@pytest.mark.parametrize("metadata", [{"createdAt": "2026-12-23T01:00:10Z"}, {}])
async def test_streaming_newer_reconnect_snapshot_beats_resent_frame(
    metadata: dict[str, str],
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test a resent frame after reconnect does not suppress a newer /state snapshot."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    base = datetime(2026, 12, 23, 1, 0, 0, tzinfo=UTC)
    gate = asyncio.Event()
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = False
    newer_state["vehicle_state"]["timestamp"] = int(
        (base + timedelta(seconds=15)).timestamp() * 1000
    )

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return newer_state

    mock_get_state.side_effect = _delayed_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.sleep(0)

    vehicle.stream_vehicle.handle_message(
        {
            **metadata,
            "isResend": True,
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def test_streaming_invalid_frame_does_not_suppress_rehydrate(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test an invalid (None) frame does not complete pending reconnect rehydration."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Initial reconnect /state fails so retry listener is registered
    mock_get_state.side_effect = TeslaFleetError()
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Invalid frame arrives while retry is pending
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [{"key": "Locked", "value": {"invalid": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN

    # Next successful /state poll still rehydrates the lock
    unlocked_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked_state["vehicle_state"]["locked"] = False
    unlocked_state["vehicle_state"]["timestamp"] = int(
        datetime(2026, 12, 23, 1, 0, 15, tzinfo=UTC).timestamp() * 1000
    )
    mock_get_state.side_effect = None
    mock_get_state.return_value = unlocked_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def test_streaming_partial_snapshots_complete_per_listener(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test alternating partial snapshots complete each streaming entity independently."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # First reconnect poll only has door lock
    door_only = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    door_only["vehicle_state"]["locked"] = False
    door_only.pop("charge_state")
    mock_get_state.return_value = door_only

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.LOCKED

    # Next poll only has cable lock; both entities should now be complete and stop retrying
    cable_only = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    cable_only["charge_state"]["charge_port_latch"] = "Disengaged"
    cable_only.pop("vehicle_state")
    mock_get_state.return_value = cable_only

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


async def test_streaming_unload_closes_stream_and_cancels_rehydrate(
    hass: HomeAssistant,
    mock_tessie_stream_start: MagicMock,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test unloading cancels an in-flight rehydrate task and closes the stream."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    stream = mock_tessie_stream_start.call_args.args[0]
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _blocked_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return TEST_VEHICLE_STATE_ONLINE

    mock_get_state.side_effect = _blocked_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await started.wait()

    stream.async_close.reset_mock()
    with patch("homeassistant.components.tessie.PLATFORMS", [Platform.LOCK]):
        assert await hass.config_entries.async_unload(entry.entry_id)

    stream.async_close.assert_awaited_once()
    assert cancelled.is_set()


async def test_streaming_multi_vin_mixed_streaming_and_polling(
    hass: HomeAssistant,
    mock_get_state_of_all_vehicles: AsyncMock,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start: MagicMock,
) -> None:
    """Test one streaming vehicle and one polling vehicle coexist cleanly."""
    two_vehicles = deepcopy(TEST_STATE_OF_ALL_VEHICLES)
    second = deepcopy(two_vehicles["results"][0])
    second["vin"] = "5YJ3E1EA1JF000002"
    second["last_state"]["display_name"] = "Second Car"
    two_vehicles["results"].append(second)
    mock_get_state_of_all_vehicles.return_value = two_vehicles
    mock_fleet_telemetry_config.side_effect = [
        LOCK_TELEMETRY_CONFIG,
        {"synced": False},
    ]

    entry = await setup_platform(hass, [Platform.LOCK])
    mock_tessie_stream_start.assert_called_once()

    first_vehicle, second_vehicle = entry.runtime_data.vehicles
    assert first_vehicle.stream_vehicle is not None
    assert second_vehicle.stream_vehicle is None
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED
    assert hass.states.get("lock.second_car_lock").state == LockState.LOCKED

    first_vehicle.stream_vehicle.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get("lock.second_car_lock").state == LockState.LOCKED


@pytest.mark.parametrize(
    ("field", "streamed", "polled"),
    [
        ("Locked", DOOR_LOCK, CABLE_LOCK),
        ("ChargePortLatch", CABLE_LOCK, DOOR_LOCK),
    ],
)
async def test_streaming_one_field_keeps_other_lock_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    field: str,
    streamed: str,
    polled: str,
) -> None:
    """Test a vehicle can use streaming for just one of its locks."""
    mock_fleet_telemetry_config.return_value = {
        "synced": True,
        "config": {"fields": {field: {"interval_seconds": 1}}},
    }
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    stream.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [
                {"key": "Locked", "value": {"booleanValue": False}},
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchDisengaged"},
                },
            ],
        }
    )
    assert hass.states.get(streamed).state == LockState.UNLOCKED
    assert hass.states.get(polled).state == LockState.LOCKED

    unlocked = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    unlocked["vehicle_state"]["locked"] = False
    unlocked["charge_state"]["charge_port_latch"] = "Disengaged"
    mock_get_state.side_effect = [unlocked, TEST_VEHICLE_STATE_ONLINE]
    for expected in (LockState.UNLOCKED, LockState.LOCKED):
        freezer.tick(TESSIE_SYNC_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(polled).state == expected
        assert hass.states.get(streamed).state == LockState.UNLOCKED


async def test_streaming_preserves_entity_registry_identity_across_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test switching to streaming and back preserves existing lock entities."""
    mock_fleet_telemetry_config.return_value = {"synced": False}
    entry = await setup_platform(hass, [Platform.LOCK])

    polling_entries = {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    assert entry.runtime_data.vehicles[0].stream_vehicle is None

    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    with patch("homeassistant.components.tessie.PLATFORMS", [Platform.LOCK]):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    streaming_entries = {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    assert entry.runtime_data.vehicles[0].stream_vehicle is not None
    assert streaming_entries == polling_entries

    mock_fleet_telemetry_config.side_effect = TimeoutError()
    with patch("homeassistant.components.tessie.PLATFORMS", [Platform.LOCK]):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.runtime_data.vehicles[0].stream_vehicle is None
    assert {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    } == polling_entries
    with patch("homeassistant.components.tessie.lock.unlock") as unlock:
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
        unlock.assert_awaited_once()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_cached_snapshot_does_not_revert_pending_command(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test reconnect with unchanged pre-command /state does not revert an unlock."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    with patch("homeassistant.components.tessie.lock.unlock"):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Reconnect returns the original pre-command locked snapshot (same timestamp)
    freezer.tick(timedelta(seconds=1))
    mock_get_state.return_value = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Once a strictly newer /state arrives (e.g., locked by another user), it applies
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = True
    newer_state["vehicle_state"]["timestamp"] += 1_000
    mock_get_state.return_value = newer_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_timestampless_live_frame_survives_cached_reconnect(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test a timestamp-less live update after connect is not overwritten by cached /state."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    base = datetime(2026, 12, 23, 1, 0, 0, tzinfo=UTC)
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": (base + timedelta(seconds=10))
            .isoformat()
            .replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()

    gate = asyncio.Event()
    cached_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    cached_state["vehicle_state"]["locked"] = True
    cached_state["vehicle_state"]["timestamp"] = int(
        (base + timedelta(seconds=11)).timestamp() * 1000
    )

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return cached_state

    mock_get_state.side_effect = _delayed_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.sleep(0)

    # Metadata-less live unlock arrives after connect
    vehicle.stream_vehicle.handle_message(
        {"data": [{"key": "Locked", "value": {"booleanValue": False}}]}
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def test_streaming_invalid_frame_recovers_on_equal_timestamp_snapshot(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test an equal-timestamp /state snapshot restores state after an invalid frame."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    t10 = datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC)
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": t10.isoformat().replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": t10.isoformat().replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"invalid": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN

    same_ts_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    same_ts_state["vehicle_state"]["locked"] = True
    same_ts_state["vehicle_state"]["timestamp"] = int(t10.timestamp() * 1000)
    mock_get_state.return_value = same_ts_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    set_stream_connected(vehicle.stream_vehicle, False)
    partial = deepcopy(same_ts_state)
    partial["vehicle_state"].pop("locked")
    mock_get_state.return_value = partial
    freezer.tick(STREAM_DISCONNECT_GRACE_PERIOD)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN

    # Repeating the repaired reading should restore the lock without further retries.
    mock_get_state.return_value = same_ts_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


async def test_streaming_pending_command_ignores_pre_command_poll_and_equal_resend(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test pre-command coordinator poll and equal-timestamp resend do not revert unlock."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # A routine coordinator poll advances coordinator timestamp before the command
    polled_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    polled_state["vehicle_state"]["locked"] = True
    polled_ts = polled_state["vehicle_state"]["timestamp"] + 10_000
    polled_state["vehicle_state"]["timestamp"] = polled_ts
    mock_get_state.return_value = polled_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    with patch("homeassistant.components.tessie.lock.unlock"):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Equal-timestamp resent frame must not revert the optimistic unlock
    polled_iso = (
        datetime.fromtimestamp(polled_ts / 1000, tz=UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": polled_iso,
            "isResend": True,
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Reconnect returning the same pre-command polled timestamp must not revert either
    freezer.tick(timedelta(seconds=1))
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def test_streaming_rejected_stale_snapshot_keeps_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test a rejected older /state snapshot after prolonged outage keeps entity unavailable."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    t100 = datetime(2026, 12, 23, 1, 1, 40, tzinfo=UTC)
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": t100.isoformat().replace("+00:00", "Z"),
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    set_stream_connected(vehicle.stream_vehicle, False)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE

    older_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    older_state["vehicle_state"]["locked"] = True
    older_state["vehicle_state"]["timestamp"] = int(
        (t100 - timedelta(seconds=5)).timestamp() * 1000
    )
    mock_get_state.return_value = older_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == STATE_UNAVAILABLE


async def test_streaming_timestampless_resend_ignored_after_state_and_mid_command(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test timestamp-less and mid-command resends do not overwrite state or skip optimistic write."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    gate = asyncio.Event()

    async def _slow_unlock(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return {"result": True}

    with patch("homeassistant.components.tessie.lock.unlock", side_effect=_slow_unlock):
        task = hass.async_create_task(
            hass.services.async_call(
                LOCK_DOMAIN,
                LockService.UNLOCK,
                {TargetKey.ENTITY_ID: [DOOR_LOCK]},
                blocking=True,
            )
        )
        await asyncio.sleep(0)

        # Mid-command historical resend must not suppress optimistic unlock
        vehicle.stream_vehicle.handle_message(
            {
                "createdAt": "2026-12-23T01:00:00Z",
                "isResend": True,
                "data": [{"key": "Locked", "value": {"booleanValue": True}}],
            }
        )
        gate.set()
        await task

    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Timestamp-less resend after optimistic unlock must also be ignored
    vehicle.stream_vehicle.handle_message(
        {
            "isResend": True,
            "data": [{"key": "Locked", "value": {"booleanValue": True}}],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED


async def test_streaming_unknown_charge_port_latch_and_malformed_lock(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test unrecognized latch values report unknown and malformed values do not advance watermark."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    t10 = datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC)
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": t10.isoformat().replace("+00:00", "Z"),
            "data": [
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchSNA"},
                },
                {"key": "Locked", "value": {"stringValue": "not-a-bool"}},
            ],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CABLE_LOCK).state == STATE_UNKNOWN
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN

    # Equal-timestamp /state snapshot recovers both entities cleanly
    same_ts_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    same_ts_state["vehicle_state"]["locked"] = False
    same_ts_state["vehicle_state"]["timestamp"] = int(t10.timestamp() * 1000)
    same_ts_state["charge_state"]["charge_port_latch"] = "Disengaged"
    same_ts_state["charge_state"]["timestamp"] = int(t10.timestamp() * 1000)
    mock_get_state.return_value = same_ts_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED


async def test_streaming_retry_snapshot_supersedes_command_and_live_frame_clears_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test retry poll with newer timestamp supersedes unlock and post-connect live frame stops retry."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Initial reconnect /state fails so retry listener is registered
    mock_get_state.side_effect = TeslaFleetError
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    with patch("homeassistant.components.tessie.lock.unlock"):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Next coordinator poll returns a strictly newer Locked snapshot -> must apply
    newer_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    newer_state["vehicle_state"]["locked"] = True
    newer_state["vehicle_state"]["timestamp"] += 5_000
    mock_get_state.side_effect = None
    mock_get_state.return_value = newer_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED

    # On a subsequent reconnect where a fresher live frame arrives while /state is in flight,
    # rehydration completes without leaving a retry listener active
    gate = asyncio.Event()
    older_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    older_state["vehicle_state"]["locked"] = True
    older_state["vehicle_state"]["timestamp"] += 6_000

    async def _delayed_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return older_state

    mock_get_state.side_effect = _delayed_state
    set_stream_connected(vehicle.stream_vehicle, False)
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.sleep(0)

    fresher_ts = older_state["vehicle_state"]["timestamp"] + 5_000
    fresher_iso = (
        datetime.fromtimestamp(fresher_ts / 1000, tz=UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": fresher_iso,
            "data": [
                {"key": "Locked", "value": {"booleanValue": False}},
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchEngaged"},
                },
            ],
        }
    )
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


@pytest.mark.parametrize(
    "finish_order",
    [
        pytest.param(("poll", "unlock"), id="poll-finishes-during-unlock"),
        pytest.param(("unlock", "poll"), id="poll-finishes-after-unlock"),
    ],
)
async def test_streaming_reconnect_ignores_poll_overlapping_unlock(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    finish_order: tuple[str, str],
) -> None:
    """Test a cached repeat of a routine poll started before unlock is ignored."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK, Platform.BINARY_SENSOR])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    cached = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    cached["vehicle_state"]["timestamp"] += 5_000
    release = {operation: asyncio.Event() for operation in finish_order}
    poll_started = asyncio.Event()
    poll_finished = asyncio.Event()
    unlock_started = asyncio.Event()

    async def _poll(**kwargs: Any) -> dict[str, Any]:
        poll_started.set()
        await release["poll"].wait()
        poll_finished.set()
        return cached

    async def _unlock(**kwargs: Any) -> dict[str, Any]:
        unlock_started.set()
        await release["unlock"].wait()
        set_stream_connected(stream, False)
        return {"result": True}

    mock_get_state.side_effect = _poll
    freezer.tick(TESSIE_SYNC_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    freezer.tick(timedelta(seconds=1))
    with patch("homeassistant.components.tessie.lock.unlock", side_effect=_unlock):
        task = hass.async_create_task(
            hass.services.async_call(
                LOCK_DOMAIN,
                LockService.UNLOCK,
                {TargetKey.ENTITY_ID: [DOOR_LOCK]},
                blocking=True,
            )
        )
        await asyncio.wait_for(unlock_started.wait(), timeout=2)
        finished = {"poll": poll_finished.wait(), "unlock": task}
        for operation in finish_order:
            freezer.tick(timedelta(seconds=1))
            release[operation].set()
            await finished[operation]

    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    mock_get_state.side_effect = None
    mock_get_state.return_value = cached
    mock_get_state.reset_mock()
    freezer.tick(timedelta(seconds=1))
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    newer = deepcopy(cached)
    newer["vehicle_state"]["timestamp"] += 5_000
    mock_get_state.return_value = newer
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_delayed_pre_command_reconnect_does_not_revert_unlock(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test an in-flight /state started before unlock does not revert the optimistic unlock."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    gate = asyncio.Event()
    intermediate_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    intermediate_state["vehicle_state"]["locked"] = True
    intermediate_state["vehicle_state"]["timestamp"] += 5_000

    async def _slow_state(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await gate.wait()
        return intermediate_state

    mock_get_state.side_effect = _slow_state
    set_stream_connected(vehicle.stream_vehicle, True)
    await asyncio.sleep(0)

    vehicle.stream_vehicle.handle_message(
        {"data": [{"key": "Locked", "value": {"booleanValue": True}}]}
    )

    # User unlocks while the pre-command reconnect /state is still in flight
    freezer.tick(timedelta(seconds=1))
    with patch("homeassistant.components.tessie.lock.unlock"):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: [DOOR_LOCK]},
            blocking=True,
        )
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # Delayed pre-command /state finishes with T+5s Locked -> must not revert unlock
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # The undated live frame predates the command and cannot complete recovery.
    partial = deepcopy(intermediate_state)
    del partial["vehicle_state"]["locked"]
    mock_get_state.side_effect = None
    mock_get_state.return_value = partial
    await _advance_poll_interval(hass, freezer)
    assert hass.states.is_state(DOOR_LOCK, LockState.UNLOCKED)

    # Next cached retry returning the identical T+5s snapshot must also not revert unlock
    mock_get_state.return_value = intermediate_state
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    # A strictly newer snapshot supersedes the pending command
    newer_state = deepcopy(intermediate_state)
    newer_state["vehicle_state"]["timestamp"] += 5_000
    mock_get_state.return_value = newer_state
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_streaming_unparseable_snapshot_keeps_rehydration_pending(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test an unrecognized /state latch value does not overwrite state or end retries."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None
    assert hass.states.get(CABLE_LOCK).state == LockState.LOCKED

    bad_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    bad_state["charge_state"]["charge_port_latch"] = "ChargePortLatchSNA"
    bad_state["charge_state"]["timestamp"] += 10_000
    mock_get_state.return_value = bad_state

    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(CABLE_LOCK).state == LockState.LOCKED

    # A subsequent valid snapshot recovers the cable lock even with an earlier timestamp
    good_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    good_state["charge_state"]["charge_port_latch"] = "Disengaged"
    good_state["charge_state"]["timestamp"] += 5_000
    mock_get_state.return_value = good_state

    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED


async def test_streaming_live_telemetry_clears_retry_during_persistent_rest_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Test valid live telemetry stops reconnect retries even while REST keeps failing."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    mock_get_state.side_effect = TeslaFleetError
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    # First retry poll still fails
    await _advance_poll_interval(hass, freezer)

    # Fresh live telemetry arrives for both locks while REST is still down
    fresh_iso = "2026-12-23T02:00:00Z"
    vehicle.stream_vehicle.handle_message(
        {
            "createdAt": fresh_iso,
            "data": [
                {"key": "Locked", "value": {"booleanValue": False}},
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchDisengaged"},
                },
            ],
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    # Retry listener was cleared immediately -> no further REST polls
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


@pytest.mark.parametrize(
    ("offset", "error", "expected"),
    [
        pytest.param(1, None, LockState.LOCKED, id="newer-snapshot"),
        pytest.param(-1, None, LockState.UNLOCKED, id="older-snapshot"),
        pytest.param(0, TeslaFleetError(), LockState.UNLOCKED, id="failed-retry"),
        pytest.param(
            0, asyncio.CancelledError(), LockState.UNLOCKED, id="cancelled-read"
        ),
    ],
)
async def test_streaming_live_update_during_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    offset: int,
    error: TeslaFleetError | asyncio.CancelledError | None,
    expected: LockState,
) -> None:
    """Test a retry already in flight can finish without keeping polling active."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None

    mock_get_state.side_effect = TeslaFleetError()
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)

    live_time = datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC)
    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["timestamp"] = int(
        (live_time + timedelta(seconds=offset)).timestamp() * 1000
    )
    response = AsyncMock(return_value=snapshot, side_effect=error)
    started = asyncio.Event()
    release = asyncio.Event()

    async def _retry(**kwargs: Any) -> dict[str, Any]:
        started.set()
        await release.wait()
        return await response()

    mock_get_state.side_effect = _retry
    freezer.tick(TESSIE_SYNC_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.wait_for(started.wait(), timeout=2)
    stream.handle_message(
        {
            "createdAt": live_time.isoformat(),
            "data": [
                {"key": "Locked", "value": {"booleanValue": False}},
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchDisengaged"},
                },
            ],
        }
    )
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == expected
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


async def test_streaming_lock_commands_are_serialized(
    hass: HomeAssistant, mock_fleet_telemetry_config: AsyncMock
) -> None:
    """A second command waits for the first response."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    await setup_platform(hass, [Platform.LOCK])
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_unlock(**kwargs: Any) -> dict[str, bool]:
        started.set()
        await release.wait()
        return {"result": True}

    async def send(service: LockService) -> None:
        await hass.services.async_call(
            LOCK_DOMAIN, service, {TargetKey.ENTITY_ID: DOOR_LOCK}, blocking=True
        )

    with (
        patch("homeassistant.components.tessie.lock.unlock", side_effect=slow_unlock),
        patch(
            "homeassistant.components.tessie.lock.lock", return_value={"result": True}
        ) as lock,
    ):
        first = hass.async_create_task(send(LockService.UNLOCK))
        await started.wait()
        second = hass.async_create_task(send(LockService.LOCK))
        try:
            lock.assert_not_awaited()
        finally:
            release.set()
        await asyncio.gather(first, second)
        lock.assert_awaited_once()

    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def _setup_partial_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> tuple[TessieStreamVehicle, dict[str, Any]]:
    """Start an outage with one missing lock reading after a live unlock."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK])
    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"].pop("locked")
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    stream.handle_message(
        {
            "createdAt": "2026-12-23T01:00:10Z",
            "data": [{"key": "Locked", "value": {"booleanValue": False}}],
        }
    )
    snapshot["vehicle_state"]["timestamp"] = int(
        datetime(2026, 12, 23, 1, 0, 10, tzinfo=UTC).timestamp() * 1000
    )
    mock_get_state.return_value = snapshot
    freezer.tick(STREAM_DISCONNECT_GRACE_PERIOD)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN
    assert hass.states.get(CABLE_LOCK).state == LockState.LOCKED

    return stream, snapshot


async def test_partial_poll_during_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """A missing field leaves only that lock unknown during polling fallback."""
    _, snapshot = await _setup_partial_poll(
        hass, freezer, mock_fleet_telemetry_config, mock_get_state
    )
    snapshot["vehicle_state"]["locked"] = True
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN

    # Only a matching reading can restore the value at the same timestamp.
    snapshot["vehicle_state"]["locked"] = False
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    snapshot["vehicle_state"]["locked"] = True
    snapshot["vehicle_state"]["timestamp"] += 1000
    await _advance_poll_interval(hass, freezer)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


@pytest.mark.parametrize(
    ("offset", "locked", "expected"),
    [
        pytest.param(0, False, LockState.UNLOCKED, id="matching"),
        pytest.param(1000, True, LockState.LOCKED, id="newer"),
    ],
)
async def test_reconnect_after_partial_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    offset: int,
    locked: bool,
    expected: LockState,
) -> None:
    """A conflicting reconnect snapshot must not end recovery for an unknown lock."""
    stream, snapshot = await _setup_partial_poll(
        hass, freezer, mock_fleet_telemetry_config, mock_get_state
    )
    snapshot["vehicle_state"]["locked"] = True
    mock_get_state.reset_mock()
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == STATE_UNKNOWN

    snapshot["vehicle_state"]["timestamp"] += offset
    snapshot["vehicle_state"]["locked"] = locked
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == expected

    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


async def test_retry_stops_when_locks_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Disabling the last lock releases the retry even during persistent failures."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    mock_get_state.side_effect = TeslaFleetError
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_awaited_once()
    for entity_id in (DOOR_LOCK, CABLE_LOCK):
        entity_registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


async def test_manual_refresh_survives_live_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """Finishing reconnect recovery must not cancel a queued manual snapshot."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    mock_get_state.side_effect = TeslaFleetError
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.reset_mock()
    for _ in range(2):
        await hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {TargetKey.ENTITY_ID: DOOR_LOCK},
            blocking=True,
        )
    mock_get_state.assert_awaited_once()
    stream.handle_message(
        {
            "createdAt": "2025-01-01T00:00:00Z",
            "data": [
                {"key": "Locked", "value": {"booleanValue": False}},
                {
                    "key": "ChargePortLatch",
                    "value": {"chargePortLatchValue": "ChargePortLatchDisengaged"},
                },
            ],
        }
    )
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["timestamp"] = 1735689610000
    mock_get_state.side_effect = None
    mock_get_state.return_value = snapshot
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_awaited_once_with(use_cache=True)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED
    assert hass.states.get(CABLE_LOCK).state == LockState.UNLOCKED
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    mock_get_state.assert_not_awaited()


@pytest.mark.parametrize(
    ("requesters", "expected_reads", "expected_state"),
    [
        pytest.param([DOOR_LOCK], 0, LockState.LOCKED, id="last"),
        pytest.param([DOOR_LOCK, CABLE_LOCK], 1, LockState.UNLOCKED, id="shared"),
    ],
)
async def test_manual_refresh_disabled_requester(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
    requesters: list[str],
    expected_reads: int,
    expected_state: LockState,
) -> None:
    """Only remaining requesters should receive a queued manual refresh."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    set_stream_connected(stream, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.reset_mock()
    for entity_id in (DOOR_LOCK, *requesters):
        await hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    mock_get_state.assert_awaited_once()
    entity_registry.async_update_entity(
        DOOR_LOCK, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["charge_state"]["timestamp"] += 1000
    snapshot["charge_state"]["charge_port_latch"] = "Disengaged"
    mock_get_state.return_value = snapshot
    mock_get_state.reset_mock()
    await _advance_poll_interval(hass, freezer)
    assert mock_get_state.await_count == expected_reads
    assert hass.states.get(CABLE_LOCK).state == expected_state


async def test_resend_after_undated_live_update(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """A dated snapshot restores ordering after an undated live frame."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None
    vehicle.stream_vehicle.handle_message(
        {"data": [{"key": "Locked", "value": {"booleanValue": False}}]}
    )
    replay = {
        "createdAt": "2026-12-23T01:00:12Z",
        "isResend": True,
        "data": [{"key": "Locked", "value": {"booleanValue": True}}],
    }
    vehicle.stream_vehicle.handle_message(replay)
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED

    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["locked"] = False
    snapshot["vehicle_state"]["timestamp"] += 1000
    mock_get_state.return_value = snapshot
    set_stream_connected(vehicle.stream_vehicle, True)
    await hass.async_block_till_done(wait_background_tasks=True)
    vehicle.stream_vehicle.handle_message(replay)
    assert hass.states.get(DOOR_LOCK).state == LockState.LOCKED


async def test_manual_refresh_during_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_fleet_telemetry_config: AsyncMock,
    mock_get_state: AsyncMock,
) -> None:
    """A request during reconnect needs a read started after the request."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.vehicles[0].stream_vehicle
    assert stream is not None
    started = asyncio.Event()
    release = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, Any]:
        started.set()
        await release.wait()
        return TEST_VEHICLE_STATE_ONLINE

    mock_get_state.side_effect = read
    set_stream_connected(stream, True)
    await asyncio.wait_for(started.wait(), timeout=2)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: DOOR_LOCK},
        blocking=True,
    )
    snapshot = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    snapshot["vehicle_state"]["locked"] = False
    snapshot["vehicle_state"]["timestamp"] += 1000
    mock_get_state.side_effect = None
    mock_get_state.return_value = snapshot
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    await _advance_poll_interval(hass, freezer)
    assert mock_get_state.await_count == 2
    assert hass.states.get(DOOR_LOCK).state == LockState.UNLOCKED
