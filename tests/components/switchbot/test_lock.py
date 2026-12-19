"""Test the switchbot locks."""

from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from switchbot import LockStatus, SwitchbotLockUltra, SwitchbotOperationError

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import (
    LOCK_LITE_SERVICE_INFO,
    LOCK_PRO_WIFI_SERVICE_INFO,
    LOCK_SERVICE_INFO,
    LOCK_ULTRA_MAX_SERVICE_INFO,
    LOCK_ULTRA_SERVICE_INFO,
    LOCK_VISION_PRO_SERVICE_INFO,
    LOCK_VISION_SERVICE_INFO,
    UWB_LOCK_SERVICE_INFO,
    WOLOCKPRO_SERVICE_INFO,
)


@pytest.mark.parametrize(
    ("sensor_type", "service_info"),
    [
        ("lock_pro", WOLOCKPRO_SERVICE_INFO),
        ("lock", LOCK_SERVICE_INFO),
        ("lock_lite", LOCK_LITE_SERVICE_INFO),
        ("lock_ultra", LOCK_ULTRA_SERVICE_INFO),
        ("lock_ultra_max", LOCK_ULTRA_MAX_SERVICE_INFO),
        ("uwb_lock", UWB_LOCK_SERVICE_INFO),
        ("lock_vision", LOCK_VISION_SERVICE_INFO),
        ("lock_vision_pro", LOCK_VISION_PRO_SERVICE_INFO),
        ("lock_pro_wifi", LOCK_PRO_WIFI_SERVICE_INFO),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method"),
    [(LockService.UNLOCK, "unlock"), (LockService.LOCK, "lock")],
)
async def test_lock_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service: str,
    mock_method: str,
    service_info: BluetoothServiceInfoBleak,
) -> None:
    """Test lock and unlock services on lock and lockpro devices."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)
    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
        **{mock_method: mocked_instance},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_id = "lock.test_name"

        await hass.services.async_call(
            LOCK_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once()


@pytest.mark.parametrize(
    ("sensor_type", "service_info"),
    [
        ("lock_pro", WOLOCKPRO_SERVICE_INFO),
        ("lock", LOCK_SERVICE_INFO),
        ("lock_lite", LOCK_LITE_SERVICE_INFO),
        ("lock_ultra", LOCK_ULTRA_SERVICE_INFO),
        ("lock_ultra_max", LOCK_ULTRA_MAX_SERVICE_INFO),
        ("uwb_lock", UWB_LOCK_SERVICE_INFO),
        ("lock_vision", LOCK_VISION_SERVICE_INFO),
        ("lock_vision_pro", LOCK_VISION_PRO_SERVICE_INFO),
        ("lock_pro_wifi", LOCK_PRO_WIFI_SERVICE_INFO),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method"),
    [(LockService.UNLOCK, "unlock_without_unlatch"), (LockService.OPEN, "unlock")],
)
async def test_lock_services_with_night_latch_enabled(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service: str,
    mock_method: str,
    service_info: BluetoothServiceInfoBleak,
) -> None:
    """Test lock service when night latch enabled."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)
    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        is_night_latch_enabled=MagicMock(return_value=True),
        update=AsyncMock(return_value=None),
        **{mock_method: mocked_instance},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_id = "lock.test_name"

        await hass.services.async_call(
            LOCK_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once()


async def test_lock_ultra_max_entities(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test Lock Ultra Max creates lock, door, and battery entities."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_MAX_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="lock_ultra_max")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("lock.test_name") is not None
    assert hass.states.get("binary_sensor.test_name") is not None
    assert hass.states.get("sensor.test_name_battery") is not None


@pytest.mark.parametrize(
    ("exception", "error_message"),
    [
        (
            SwitchbotOperationError("Operation failed"),
            "An error occurred while performing the action: Operation failed",
        ),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method"),
    [
        (LockService.LOCK, "lock"),
        (LockService.OPEN, "unlock"),
        (LockService.UNLOCK, "unlock_without_unlatch"),
    ],
)
async def test_exception_handling_lock_service(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    mock_method: str,
    exception: Exception,
    error_message: str,
) -> None:
    """Test exception handling for lock service with exception."""
    inject_bluetooth_service_info(hass, LOCK_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="lock")
    entry.add_to_hass(hass)
    entity_id = "lock.test_name"

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        is_night_latch_enabled=MagicMock(return_value=True),
        update=AsyncMock(return_value=None),
        **{mock_method: AsyncMock(side_effect=exception)},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LOCK_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


async def test_lock_ultra_half_lock_state_shows_locked(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test that Lock Ultra in HALF_LOCKED state shows as locked in HA UI."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="lock_ultra")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
        get_lock_status=MagicMock(return_value=LockStatus.HALF_LOCKED),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        lock_state = hass.states.get("lock.test_name")
        assert lock_state is not None
        assert lock_state.state == LockState.LOCKED


@pytest.mark.parametrize(
    ("lock_status", "expected_state"),
    [
        (LockStatus.HALF_LOCKED, STATE_ON),
        (LockStatus.LOCKED, STATE_OFF),
    ],
)
async def test_lock_ultra_half_locked_binary_sensor(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    lock_status: LockStatus,
    expected_state: str,
) -> None:
    """Test half_locked binary sensor state reflects Lock Ultra lock status."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="lock_ultra")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
        get_lock_status=MagicMock(return_value=lock_status),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        sensor_state = hass.states.get("binary_sensor.test_name_half_locked")
        assert sensor_state is not None
        assert sensor_state.state == expected_state


async def test_non_lock_ultra_no_half_locked_binary_sensor(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test half_locked binary sensor is absent for non-Lock-Ultra devices."""
    inject_bluetooth_service_info(hass, LOCK_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="lock")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert hass.states.get("binary_sensor.test_name_half_locked") is None


async def test_lock_ultra_half_locked_binary_sensor_unknown(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test half_locked binary sensor is unknown when lock status is unavailable."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="lock_ultra")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.lock.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
        get_lock_status=MagicMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        sensor_state = hass.states.get("binary_sensor.test_name_half_locked")
        assert sensor_state is not None
        assert sensor_state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("sensor_type", "service_info"),
    [
        ("lock_ultra", LOCK_ULTRA_SERVICE_INFO),
        ("lock_ultra_max", LOCK_ULTRA_MAX_SERVICE_INFO),
    ],
)
async def test_lock_ultra_uses_lock_ultra_class(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service_info: BluetoothServiceInfoBleak,
) -> None:
    """Test Lock Ultra and Ultra Max use the class that reads their basic info."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)

    with patch.object(SwitchbotLockUltra, "update", AsyncMock(return_value=None)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert isinstance(entry.runtime_data.device, SwitchbotLockUltra)


async def test_uwb_lock_uses_ultra_class(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Set up a saved UWB Lock entry with the Ultra implementation."""
    inject_bluetooth_service_info(hass, UWB_LOCK_SERVICE_INFO)
    entry = mock_entry_encrypted_factory(sensor_type="uwb_lock")
    entry.add_to_hass(hass)
    with patch.object(SwitchbotLockUltra, "update", return_value=None):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert isinstance(entry.runtime_data.device, SwitchbotLockUltra)
    assert hass.states.get("sensor.test_name_battery").state == "100"
    assert hass.states.get("binary_sensor.test_name").state == STATE_ON
