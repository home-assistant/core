"""Tests for Xthings Cloud lock platform."""

import asyncio
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from ha_xthings_cloud import XthingsCloudApiError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.components.xthings_cloud.lock import TRANSITION_TIMEOUT
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_device_by_id, setup_integration


async def test_locks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test lock entities are created correctly."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.parametrize(
    ("service", "method"),
    [
        (LockService.LOCK, "async_lock_lock"),
        (LockService.UNLOCK, "async_lock_unlock"),
    ],
)
async def test_lock_lock_unlock(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    service: str,
    method: str,
) -> None:
    """Test locking and unlocking a lock."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LOCK_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    getattr(mock_api_client, method).assert_called_once_with("dev_lock_001")


async def test_lock_unavailable_when_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
) -> None:
    """Test lock shows unavailable when device is offline."""
    get_device_by_id(mock_api_client, "dev_lock_001")["online"] = False
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("lock.front_door_lock")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_updating_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    mock_websocket: AsyncMock,
) -> None:
    """Test updating state."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("lock.front_door_lock")
    assert state is not None
    assert state.state == LockState.LOCKED.value

    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001",
        {
            "locked": True,
            "is_locked": False,
            "jammed": False,
            "battery": 80,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("lock.front_door_lock")
    assert state is not None
    assert state.state == LockState.UNLOCKED.value


async def test_unlocking_until_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    mock_websocket: AsyncMock,
) -> None:
    """Test the lock shows unlocking until the lock reports the change."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    assert hass.states.get("lock.front_door_lock").state == LockState.UNLOCKING

    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001", {"locked": False, "jammed": False}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.UNLOCKED

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKING

    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001", {"locked": True, "jammed": False}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKED


async def test_no_transition_for_current_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
) -> None:
    """Test locking a locked lock does not show locking."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    mock_api_client.async_lock_lock.assert_called_once_with("dev_lock_001")
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKED


async def test_transition_ends_when_jammed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    mock_websocket: AsyncMock,
) -> None:
    """Test a jam ends the transition."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001", {"locked": False, "jammed": True}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.JAMMED

    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001", {"locked": False, "jammed": False}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.UNLOCKED


async def test_transition_times_out(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the transition ends and the state is refreshed when no report arrives."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    assert hass.states.get("lock.front_door_lock").state == LockState.UNLOCKING
    mock_api_client.async_get_devices.reset_mock()

    freezer.tick(TRANSITION_TIMEOUT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKED
    mock_api_client.async_get_devices.assert_called_once()


async def test_transition_ends_when_command_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
) -> None:
    """Test a failed command does not leave the lock unlocking."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    mock_api_client.async_lock_unlock.side_effect = XthingsCloudApiError("boom")
    with pytest.raises(XthingsCloudApiError):
        await hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: "lock.front_door_lock"},
            blocking=True,
        )
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKED


async def test_lock_before_unlock_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    mock_websocket: AsyncMock,
) -> None:
    """Test a lock sent before an unlock is reported shows locking until reported."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    for service in (LockService.UNLOCK, LockService.LOCK):
        await hass.services.async_call(
            LOCK_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "lock.front_door_lock"},
            blocking=True,
        )
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKING

    # A push from another device must not end the transition on the stale status.
    mock_websocket.call_args[1]["on_device_status"]("dev_plug_001", {"on": True})
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKING

    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001", {"locked": False, "jammed": False}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKING

    mock_websocket.call_args[1]["on_device_status"](
        "dev_lock_001", {"locked": True, "jammed": False}
    )
    await hass.async_block_till_done()
    assert hass.states.get("lock.front_door_lock").state == LockState.LOCKED


async def test_old_failure_keeps_new_transition(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
) -> None:
    """Test a failed earlier command does not end a later command's transition."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    release = asyncio.Event()
    calls = 0

    async def unlock(device_id: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            await release.wait()
            raise XthingsCloudApiError("boom")

    mock_api_client.async_lock_unlock.side_effect = unlock
    first = hass.async_create_task(
        hass.services.async_call(
            LOCK_DOMAIN,
            LockService.UNLOCK,
            {TargetKey.ENTITY_ID: "lock.front_door_lock"},
            blocking=True,
        )
    )
    await asyncio.sleep(0.01)
    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    release.set()
    with pytest.raises(XthingsCloudApiError):
        await first
    assert hass.states.get("lock.front_door_lock").state == LockState.UNLOCKING


async def test_removed_lock_unavailable_during_transition(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a lock removed from the account becomes unavailable."""
    with patch("homeassistant.components.xthings_cloud.PLATFORMS", [Platform.LOCK]):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.front_door_lock"},
        blocking=True,
    )
    mock_api_client.async_get_devices.return_value = []
    freezer.tick(TRANSITION_TIMEOUT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("lock.front_door_lock").state == STATE_UNAVAILABLE
