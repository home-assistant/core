"""Tests for Tessie Fleet Telemetry streaming setup and lock entities."""

import asyncio
from copy import deepcopy
from datetime import timedelta
import logging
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
from homeassistant.components.tessie.coordinator import TESSIE_SYNC_INTERVAL
from homeassistant.components.tessie.entity import STREAM_DISCONNECT_GRACE_PERIOD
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
) -> None:
    """Test lock entities hydrated from /state and updated via Fleet Telemetry."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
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
    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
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
) -> None:
    """Test streaming entities tolerate brief disconnects and go unavailable after grace period."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    vehicle = entry.runtime_data.vehicles[0]
    assert vehicle.stream_vehicle is not None

    # Connect, then briefly disconnect and reconnect before grace period expires
    vehicle.stream_vehicle._set_connected(True)
    vehicle.stream_vehicle._set_connected(False)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD - 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    vehicle.stream_vehicle._set_connected(True)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED

    # Prolonged disconnect marks entities unavailable, and reconnect restores them
    vehicle.stream_vehicle._set_connected(False)
    freezer.tick(timedelta(seconds=STREAM_DISCONNECT_GRACE_PERIOD))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == STATE_UNAVAILABLE

    vehicle.stream_vehicle._set_connected(True)
    await hass.async_block_till_done()
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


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

    async def _delayed_state() -> dict:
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
