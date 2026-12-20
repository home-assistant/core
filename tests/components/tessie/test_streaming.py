"""Tests for Tessie Fleet Telemetry streaming setup and lock entities."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from tesla_fleet_api.exceptions import InvalidToken, NotFound, TeslaFleetError

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.components.tessie.coordinator import TESSIE_SYNC_INTERVAL
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .common import setup_platform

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
    mock_tessie_stream_start,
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


async def test_streaming_fallback_on_config_error(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
    mock_tessie_stream_start,
) -> None:
    """Test fallback to polling when fleet_telemetry_config fails."""
    mock_fleet_telemetry_config.side_effect = TeslaFleetError()

    entry = await setup_platform(hass, [Platform.LOCK])

    mock_tessie_stream_start.assert_not_called()
    assert entry.runtime_data.stream is None
    assert entry.runtime_data.vehicles[0].stream_vehicle is None
    assert hass.states.get("lock.test_lock").state == LockState.LOCKED


async def test_streaming_error_reauth_handling(
    hass: HomeAssistant,
    mock_fleet_telemetry_config: AsyncMock,
) -> None:
    """Test reauth triggers on InvalidToken but not on NotFound."""
    mock_fleet_telemetry_config.return_value = LOCK_TELEMETRY_CONFIG

    entry = await setup_platform(hass, [Platform.LOCK])
    stream = entry.runtime_data.stream
    assert stream is not None
    assert stream.on_auth_error is not None

    with patch.object(entry, "async_start_reauth") as mock_reauth:
        stream.on_auth_error(NotFound())
        mock_reauth.assert_not_called()

        stream.on_auth_error(InvalidToken())
        mock_reauth.assert_called_once_with(hass)
