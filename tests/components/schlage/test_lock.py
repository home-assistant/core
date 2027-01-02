"""Test schlage lock."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
import probatio
from pyschlage.aio import AccessCode, NewAccessCode
from pyschlage.code import (
    DaysOfWeek,
    MultiRecurringSchedule,
    RecurringSchedule,
    TemporarySchedule,
)
from pyschlage.exceptions import Error as SchlageError
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.components.schlage.const import DOMAIN, UPDATE_INTERVAL
from homeassistant.components.schlage.services import SchlageService
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import entity_registry as er

from . import MockSchlageConfigEntry


async def test_lock_attributes(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test lock attributes."""
    with patch("homeassistant.components.schlage.PLATFORMS", [Platform.LOCK]):
        config_entry = await mock_add_config_entry()
        await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_lock_jammed(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test lock jammed state."""
    mock_lock.is_locked = False
    mock_lock.is_jammed = True
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.state == LockState.JAMMED


async def test_lock_disconnected(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test lock unavailable when disconnected."""
    mock_lock.connected = False
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.state == STATE_UNAVAILABLE


async def test_lock_services(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_lock_factory: Callable[[], Mock],
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test lock services."""
    locked_lock = mock_lock_factory()
    locked_lock.is_locked = True
    mock_schlage.set_locked.return_value = locked_lock

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        service_data={TargetKey.ENTITY_ID: "lock.vault_door"},
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_schlage.set_locked.assert_called_once_with(mock_lock, True)
    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.state == LockState.LOCKED
    mock_schlage.set_locked.reset_mock()

    unlocked_lock = mock_lock_factory()
    unlocked_lock.is_locked = False
    mock_schlage.set_locked.return_value = unlocked_lock

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        service_data={TargetKey.ENTITY_ID: "lock.vault_door"},
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_schlage.set_locked.assert_called_once_with(locked_lock, False)
    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.state == LockState.UNLOCKED

    await hass.config_entries.async_unload(mock_added_config_entry.entry_id)


async def test_lock_service_device_removed_during_command(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock_factory: Callable[[], Mock],
    mock_added_config_entry: MockSchlageConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test command completes cleanly if the lock is removed while in flight."""
    coordinator = mock_added_config_entry.runtime_data
    updated_lock = mock_lock_factory()
    updated_lock.is_locked = True

    async def _set_locked(lock: Mock, locked: bool) -> Mock:
        refreshed = asyncio.Event()
        unsub = coordinator.async_add_listener(refreshed.set)
        mock_schlage.get_locks.return_value = []
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        try:
            await refreshed.wait()
        finally:
            unsub()
        return updated_lock

    mock_schlage.set_locked.side_effect = _set_locked

    first_task = hass.async_create_task(
        hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            service_data={TargetKey.ENTITY_ID: "lock.vault_door"},
            blocking=True,
        )
    )
    queued_task = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            service_data={TargetKey.ENTITY_ID: "switch.vault_door_keypress_beep"},
            blocking=True,
        )
    )
    await first_task
    with pytest.raises(HomeAssistantError) as exc_info:
        await queued_task
    await hass.async_block_till_done()
    assert exc_info.value.translation_key == "schlage_command_failed"
    assert coordinator.data == {}
    mock_schlage.set_beeper.assert_not_called()


async def test_lock_command_preserved_during_inflight_poll(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock_factory: Callable[[], Mock],
    mock_added_config_entry: MockSchlageConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older in-flight poll does not overwrite a newer command snapshot."""
    stale_unlocked_lock = mock_lock_factory()
    stale_unlocked_lock.is_locked = False
    locked_lock = mock_lock_factory()
    locked_lock.is_locked = True

    logs_started = asyncio.Event()
    release_logs = asyncio.Event()

    async def _slow_get_logs(lock: Mock) -> list[Any]:
        logs_started.set()
        await release_logs.wait()
        return []

    mock_schlage.get_locks.return_value = [stale_unlocked_lock]
    mock_schlage.get_logs.side_effect = _slow_get_logs
    mock_schlage.set_locked.return_value = locked_lock

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await logs_started.wait()

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        service_data={TargetKey.ENTITY_ID: "lock.vault_door"},
        blocking=True,
    )
    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.state == LockState.LOCKED

    release_logs.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.state == LockState.LOCKED


async def test_overlapping_cross_platform_commands_serialized(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_lock_factory: Callable[[], Mock],
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test cross-platform commands on the same device are serialized."""
    beeper_off_lock = mock_lock_factory()
    beeper_off_lock.beeper_enabled = False
    beeper_off_lock.is_locked = False

    beeper_started = asyncio.Event()
    release_beeper = asyncio.Event()

    async def _slow_set_beeper(lock: Mock, enabled: bool) -> Mock:
        assert lock is mock_lock
        assert not enabled
        beeper_started.set()
        await release_beeper.wait()
        return beeper_off_lock

    async def _set_locked(lock: Mock, locked: bool) -> Mock:
        assert lock is beeper_off_lock
        assert locked
        updated = mock_lock_factory()
        updated.beeper_enabled = lock.beeper_enabled
        updated.is_locked = True
        return updated

    mock_schlage.set_beeper.side_effect = _slow_set_beeper
    mock_schlage.set_locked.side_effect = _set_locked

    beeper_task = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            service_data={TargetKey.ENTITY_ID: "switch.vault_door_keypress_beep"},
            blocking=True,
        )
    )
    await beeper_started.wait()

    lock_task = hass.async_create_task(
        hass.services.async_call(
            LOCK_DOMAIN,
            LockService.LOCK,
            service_data={TargetKey.ENTITY_ID: "lock.vault_door"},
            blocking=True,
        )
    )
    await asyncio.sleep(0)
    mock_schlage.set_locked.assert_not_called()

    release_beeper.set()
    await asyncio.gather(beeper_task, lock_task)
    await hass.async_block_till_done()

    mock_schlage.set_locked.assert_called_once_with(beeper_off_lock, True)
    beeper_state = hass.states.get("switch.vault_door_keypress_beep")
    assert beeper_state is not None
    assert beeper_state.state == STATE_OFF
    lock_state = hass.states.get("lock.vault_door")
    assert lock_state is not None
    assert lock_state.state == LockState.LOCKED


@pytest.mark.parametrize(
    "service",
    [
        pytest.param(LockService.LOCK, id="lock"),
        pytest.param(LockService.UNLOCK, id="unlock"),
    ],
)
@pytest.mark.usefixtures("mock_added_config_entry")
async def test_lock_services_api_error(
    hass: HomeAssistant,
    mock_schlage: Mock,
    service: LockService,
) -> None:
    """Test lock services raise HomeAssistantError on API failure."""
    mock_schlage.set_locked.side_effect = SchlageError("API error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            LOCK_DOMAIN,
            service,
            service_data={TargetKey.ENTITY_ID: "lock.vault_door"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_command_failed"


async def test_changed_by(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test population of the changed_by attribute."""
    mock_lock.last_changed_by.reset_mock()
    mock_lock.last_changed_by.return_value = "access code - foo"
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    lock = hass.states.get("lock.vault_door")
    assert lock is not None
    assert lock.attributes["changed_by"] == "access code - foo"


@pytest.mark.parametrize(
    "notify_on_use",
    [
        True,
        False,
    ],
    ids=["notify-true", "notify-false"],
)
async def test_add_code_service(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    notify_on_use: bool,
) -> None:
    """Test add_code service."""
    mock_schlage.get_access_codes.return_value = []

    await hass.services.async_call(
        DOMAIN,
        SchlageService.ADD_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "test_user",
            "code": "1234",
            "notify_on_use": notify_on_use,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.get_access_codes.assert_called_once_with(mock_lock)
    mock_schlage.add_access_code.assert_called_once()
    lock_arg, code_arg = mock_schlage.add_access_code.call_args[0]
    assert lock_arg is mock_lock
    assert isinstance(code_arg, NewAccessCode)
    assert code_arg.name == "test_user"
    assert code_arg.code == "1234"
    assert code_arg.notify_on_use == notify_on_use


async def test_add_code_service_integer_code(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service with an integer code."""
    mock_schlage.get_access_codes.return_value = []

    await hass.services.async_call(
        DOMAIN,
        SchlageService.ADD_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "test_user",
            "code": 1234,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.get_access_codes.assert_called_once_with(mock_lock)
    mock_schlage.add_access_code.assert_called_once()
    _, code_arg = mock_schlage.add_access_code.call_args[0]
    assert isinstance(code_arg, NewAccessCode)
    assert code_arg.name == "test_user"
    assert code_arg.code == "1234"


async def test_add_code_service_default_notify_on_use_value(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service."""
    mock_schlage.get_access_codes.return_value = []

    await hass.services.async_call(
        DOMAIN,
        SchlageService.ADD_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "test_user",
            "code": "1234",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.get_access_codes.assert_called_once_with(mock_lock)
    mock_schlage.add_access_code.assert_called_once()
    _, code_arg = mock_schlage.add_access_code.call_args[0]
    assert isinstance(code_arg, NewAccessCode)
    assert code_arg.name == "test_user"
    assert code_arg.code == "1234"
    assert code_arg.notify_on_use


@pytest.mark.parametrize(
    "code",
    [
        "abc",
        "123",
        "123456789",
        "12ab",
    ],
    ids=["non_digits", "too_short", "too_long", "mixed"],
)
@pytest.mark.usefixtures("mock_added_config_entry")
async def test_add_code_service_invalid_code(
    hass: HomeAssistant,
    code: str,
) -> None:
    """Test add_code service rejects invalid PIN codes."""
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": code,
                "notify_on_use": False,
            },
            blocking=True,
        )


async def test_add_code_service_duplicate_name(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service with duplicate name."""
    existing_code = AccessCode(
        access_code_id="1",
        device_id="test",
        device_type="be489",
        name="test_user",
        code="5678",
    )
    mock_schlage.get_access_codes.return_value = [existing_code]

    with pytest.raises(
        ServiceValidationError,
        match='A PIN code with the name "test_user" already exists on the lock',
    ) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": "1234",
                "notify_on_use": False,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_name_exists"
    assert exc_info.value.translation_placeholders == {"name": "test_user"}


async def test_add_code_service_duplicate_code(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service with duplicate code."""
    existing_code = AccessCode(
        access_code_id="1",
        device_id="test",
        device_type="be489",
        name="existing_user",
        code="1234",
    )
    mock_schlage.get_access_codes.return_value = [existing_code]

    with pytest.raises(
        ServiceValidationError,
        match="A PIN code with this value already exists on the lock",
    ) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": "1234",
                "notify_on_use": False,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_code_exists"


async def test_delete_code_service(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test delete_code service."""
    existing_code = AccessCode(
        access_code_id="1",
        device_id="test",
        device_type="be489",
        name="test_user",
        code="1234",
    )
    mock_schlage.get_access_codes.return_value = [existing_code]

    await hass.services.async_call(
        DOMAIN,
        SchlageService.DELETE_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "test_user",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.get_access_codes.assert_called_once_with(mock_lock)
    mock_schlage.delete_access_code.assert_called_once_with(existing_code)


async def test_delete_code_service_case_insensitive(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test delete_code service is case insensitive."""
    existing_code = AccessCode(
        access_code_id="1",
        device_id="test",
        device_type="be489",
        name="Test_User",
        code="1234",
    )
    mock_schlage.get_access_codes.return_value = [existing_code]

    await hass.services.async_call(
        DOMAIN,
        SchlageService.DELETE_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "test_user",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.delete_access_code.assert_called_once_with(existing_code)


async def test_delete_code_service_nonexistent_code(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test delete_code service with nonexistent code."""
    mock_schlage.get_access_codes.return_value = []

    # Should not raise an error, just return silently
    await hass.services.async_call(
        DOMAIN,
        SchlageService.DELETE_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "nonexistent",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_schlage.delete_access_code.assert_not_called()


async def test_get_codes_service(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test get_codes service."""
    code1 = AccessCode(
        access_code_id="ac_001",
        device_id="test",
        device_type="be489",
        name="user1",
        code="1234",
        schedule=None,
    )
    code2 = AccessCode(
        access_code_id="ac_002",
        device_id="test",
        device_type="be489",
        name="user2",
        code="5678",
        schedule=None,
    )
    mock_schlage.get_access_codes.return_value = [code1, code2]

    response = await hass.services.async_call(
        DOMAIN,
        SchlageService.GET_CODES,
        service_data={
            "entity_id": "lock.vault_door",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert response == {
        "lock.vault_door": {
            "ac_001": {
                "name": "user1",
                "code": "1234",
                "access_code_id": "ac_001",
                "schedule": None,
            },
            "ac_002": {
                "name": "user2",
                "code": "5678",
                "access_code_id": "ac_002",
                "schedule": None,
            },
        }
    }


_WEEKDAY_DAYS = DaysOfWeek(
    sun=False, mon=True, tue=False, wed=True, thu=False, fri=True, sat=False
)
_EXPECTED_WEEKDAY_DAYS = {
    "sun": False,
    "mon": True,
    "tue": False,
    "wed": True,
    "thu": False,
    "fri": True,
    "sat": False,
}

_WEEKEND_DAYS = DaysOfWeek(
    sun=True, mon=False, tue=False, wed=False, thu=False, fri=False, sat=True
)
_EXPECTED_WEEKEND_DAYS = {
    "sun": True,
    "mon": False,
    "tue": False,
    "wed": False,
    "thu": False,
    "fri": False,
    "sat": True,
}

_MORNING_WINDOW = RecurringSchedule(
    days_of_week=_WEEKDAY_DAYS,
    start_hour=8,
    start_minute=5,
    end_hour=18,
    end_minute=30,
)

_EVENING_WINDOW = RecurringSchedule(
    days_of_week=_WEEKEND_DAYS,
    start_hour=20,
    start_minute=0,
    end_hour=22,
    end_minute=45,
)

_EXPECTED_MORNING_WINDOW = {
    "days_of_week": _EXPECTED_WEEKDAY_DAYS,
    "start_time": "08:05:00",
    "end_time": "18:30:00",
}

_EXPECTED_EVENING_WINDOW = {
    "days_of_week": _EXPECTED_WEEKEND_DAYS,
    "start_time": "20:00:00",
    "end_time": "22:45:00",
}

_TEMPORARY_START = datetime(2025, 1, 1, 8, 0, 0)
_TEMPORARY_END = datetime(2025, 1, 1, 18, 0, 0)
_LATER_TEMPORARY_START = datetime(2025, 1, 2, 8, 0, 0)


@pytest.mark.parametrize(
    ("schedule", "expected_schedule"),
    [
        pytest.param(
            _MORNING_WINDOW,
            {"type": "recurring", **_EXPECTED_MORNING_WINDOW},
            id="recurring",
        ),
        pytest.param(
            MultiRecurringSchedule(_MORNING_WINDOW, _EVENING_WINDOW),
            {
                "type": "multi_recurring",
                "windows": [_EXPECTED_MORNING_WINDOW, _EXPECTED_EVENING_WINDOW],
            },
            id="multi-recurring-two-windows",
        ),
        pytest.param(
            MultiRecurringSchedule(_MORNING_WINDOW, None),
            {"type": "multi_recurring", "windows": [_EXPECTED_MORNING_WINDOW]},
            id="multi-recurring-one-window",
        ),
    ],
)
async def test_get_codes_service_schedule_time_values(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    schedule: MultiRecurringSchedule | RecurringSchedule,
    expected_schedule: dict[str, Any],
) -> None:
    """Test get_codes combines recurring hour and minute into time values."""
    mock_schlage.get_access_codes.return_value = [
        AccessCode(
            access_code_id="1",
            device_id="test",
            device_type="be489",
            name="user1",
            code="1234",
            schedule=schedule,
        )
    ]

    response = await hass.services.async_call(
        DOMAIN,
        SchlageService.GET_CODES,
        service_data={
            "entity_id": "lock.vault_door",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert response == {
        "lock.vault_door": {
            "1": {
                "name": "user1",
                "code": "1234",
                "access_code_id": "1",
                "schedule": expected_schedule,
            }
        }
    }


@pytest.mark.parametrize(
    ("time_zone", "start", "end", "expected_start", "expected_end"),
    [
        pytest.param(
            "UTC",
            _TEMPORARY_START,
            _TEMPORARY_END,
            "2025-01-01T08:00:00+00:00",
            "2025-01-01T18:00:00+00:00",
            id="utc",
        ),
        pytest.param(
            "America/New_York",
            _TEMPORARY_START,
            _TEMPORARY_END,
            "2025-01-01T08:00:00-05:00",
            "2025-01-01T18:00:00-05:00",
            id="est",
        ),
        pytest.param(
            "America/New_York",
            datetime(2026, 9, 1, 8, 0, 0),
            datetime(2026, 9, 1, 18, 0, 0),
            "2026-09-01T08:00:00-04:00",
            "2026-09-01T18:00:00-04:00",
            id="edt",
        ),
        pytest.param(
            "America/New_York",
            datetime(2026, 3, 7, 15, 0, 0),
            datetime(2026, 3, 9, 11, 0, 0),
            "2026-03-07T15:00:00-05:00",
            "2026-03-09T11:00:00-04:00",
            id="straddling_spring_forward",
        ),
        pytest.param(
            "America/New_York",
            datetime(2026, 11, 1, 1, 30, 0),
            datetime(2026, 11, 1, 12, 0, 0),
            "2026-11-01T01:30:00-04:00",
            "2026-11-01T12:00:00-05:00",
            id="dst_fall_back_fold",
        ),
        pytest.param(
            "America/New_York",
            datetime(2026, 3, 8, 2, 30, 0),
            datetime(2026, 3, 8, 18, 0, 0),
            "2026-03-08T02:30:00",
            "2026-03-08T18:00:00",
            id="nonexistent_dst_gap_fallback",
        ),
    ],
)
async def test_get_codes_service_temporary_schedule(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    time_zone: str,
    start: datetime,
    end: datetime,
    expected_start: str,
    expected_end: str,
) -> None:
    """Test get_codes serializes a temporary schedule through the public action."""
    await hass.config.async_set_time_zone(time_zone)
    mock_schlage.get_access_codes.return_value = [
        AccessCode(
            access_code_id="ac_001",
            device_id="test",
            device_type="be489",
            name="temp_user",
            code="1234",
            schedule=TemporarySchedule(start=start, end=end),
        )
    ]

    response = await hass.services.async_call(
        DOMAIN,
        SchlageService.GET_CODES,
        service_data={
            "entity_id": "lock.vault_door",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert response == {
        "lock.vault_door": {
            "ac_001": {
                "name": "temp_user",
                "code": "1234",
                "access_code_id": "ac_001",
                "schedule": {
                    "type": "temporary",
                    "start_datetime": expected_start,
                    "end_datetime": expected_end,
                },
            }
        }
    }


async def test_get_codes_service_empty_codes(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test get_codes service with empty codes list."""
    mock_schlage.get_access_codes.return_value = []

    response = await hass.services.async_call(
        DOMAIN,
        SchlageService.GET_CODES,
        service_data={
            "entity_id": "lock.vault_door",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert response == {"lock.vault_door": {}}


@pytest.fixture
def existing_access_code() -> AccessCode:
    """Return an access code stored on the lock."""
    return AccessCode(
        access_code_id="ac_001",
        device_id="test",
        device_type="be489",
        name="user1",
        code="1234",
        schedule=None,
    )


@pytest.fixture
def replaced_lock(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_lock_factory: Callable[[], Mock],
    mock_added_config_entry: MockSchlageConfigEntry,
    existing_access_code: AccessCode,
) -> None:
    """Replace the coordinator's lock while access codes are being fetched."""
    coordinator = mock_added_config_entry.runtime_data
    new_lock = mock_lock_factory()

    async def _async_scheduled_refresh() -> None:
        refreshed = asyncio.Event()
        unsub = coordinator.async_add_listener(refreshed.set)
        mock_schlage.get_locks.return_value = [new_lock]
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        try:
            await refreshed.wait()
        finally:
            unsub()
        assert coordinator.data[mock_lock.device_id].lock is new_lock

    async def _get_access_codes(lock: Mock) -> list[AccessCode]:
        await _async_scheduled_refresh()
        return [existing_access_code]

    mock_schlage.get_access_codes.side_effect = _get_access_codes


@pytest.mark.usefixtures("replaced_lock")
async def test_get_codes_service_lock_replaced_during_refresh(
    hass: HomeAssistant,
) -> None:
    """Test get_codes returns codes when the lock is replaced mid-refresh."""
    response = await hass.services.async_call(
        DOMAIN,
        SchlageService.GET_CODES,
        service_data={
            "entity_id": "lock.vault_door",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert response == {
        "lock.vault_door": {
            "ac_001": {
                "name": "user1",
                "code": "1234",
                "access_code_id": "ac_001",
                "schedule": None,
            },
        }
    }


@pytest.mark.usefixtures("replaced_lock")
async def test_add_code_service_lock_replaced_during_refresh(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
) -> None:
    """Test add_code uses the fetched lock snapshot when replaced mid-refresh."""
    await hass.services.async_call(
        DOMAIN,
        SchlageService.ADD_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "user2",
            "code": "5678",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.add_access_code.assert_called_once()
    assert mock_schlage.add_access_code.call_args[0][0] is mock_lock


@pytest.mark.parametrize(
    ("name", "code", "translation_key"),
    [
        pytest.param("user1", "5678", "schlage_name_exists", id="duplicate_name"),
        pytest.param("user2", "1234", "schlage_code_exists", id="duplicate_code"),
    ],
)
@pytest.mark.usefixtures("replaced_lock")
async def test_add_code_service_duplicate_lock_replaced_during_refresh(
    hass: HomeAssistant,
    mock_schlage: Mock,
    name: str,
    code: str,
    translation_key: str,
) -> None:
    """Test add_code rejects duplicates when the lock is replaced mid-refresh."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": name,
                "code": code,
            },
            blocking=True,
        )
    await hass.async_block_till_done()

    assert exc_info.value.translation_key == translation_key
    mock_schlage.add_access_code.assert_not_called()


@pytest.mark.usefixtures("replaced_lock")
async def test_delete_code_service_lock_replaced_during_refresh(
    hass: HomeAssistant,
    mock_schlage: Mock,
    existing_access_code: AccessCode,
) -> None:
    """Test delete_code finds codes when the lock is replaced mid-refresh."""
    await hass.services.async_call(
        DOMAIN,
        SchlageService.DELETE_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "user1",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.delete_access_code.assert_called_once_with(existing_access_code)


async def test_delete_code_service_nonexistent_code_with_existing_codes(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test delete_code service with nonexistent code when other codes exist."""
    existing_code = AccessCode(
        access_code_id="1",
        device_id="test",
        device_type="be489",
        name="existing_user",
        code="1234",
    )
    mock_schlage.get_access_codes.return_value = [existing_code]

    # Try to delete a code that doesn't exist
    await hass.services.async_call(
        DOMAIN,
        SchlageService.DELETE_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "nonexistent_user",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.delete_access_code.assert_not_called()


async def test_add_code_service_refresh_error(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service raises HomeAssistantError on refresh failure."""
    mock_schlage.get_access_codes.side_effect = SchlageError("API error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": "1234",
                "notify_on_use": False,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_refresh_failed"


async def test_add_code_service_api_error(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service raises HomeAssistantError on add failure."""
    mock_schlage.get_access_codes.return_value = []
    mock_schlage.add_access_code.side_effect = SchlageError("API error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": "1234",
                "notify_on_use": False,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_add_code_failed"


async def test_delete_code_service_api_error(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test delete_code service raises HomeAssistantError on delete failure."""
    existing_code = AccessCode(
        access_code_id="1",
        device_id="test",
        device_type="be489",
        name="test_user",
        code="1234",
    )
    mock_schlage.get_access_codes.return_value = [existing_code]
    mock_schlage.delete_access_code.side_effect = SchlageError("API error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.DELETE_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_delete_code_failed"


async def test_get_codes_service_refresh_error(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test get_codes service raises HomeAssistantError on refresh failure."""
    mock_schlage.get_access_codes.side_effect = SchlageError("API error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.GET_CODES,
            service_data={
                "entity_id": "lock.vault_door",
            },
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "schlage_refresh_failed"


async def test_add_code_service_temporary_pin(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test add_code service with both datetimes creates a temporary PIN."""
    mock_schlage.get_access_codes.return_value = []

    await hass.services.async_call(
        DOMAIN,
        SchlageService.ADD_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "temp_user",
            "code": "1234",
            "notify_on_use": True,
            "start_datetime": _TEMPORARY_START.isoformat(),
            "end_datetime": _TEMPORARY_END.isoformat(),
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.add_access_code.assert_called_once()
    _, code_arg = mock_schlage.add_access_code.call_args[0]
    assert isinstance(code_arg, NewAccessCode)
    assert code_arg.name == "temp_user"
    assert code_arg.code == "1234"
    assert isinstance(code_arg.schedule, TemporarySchedule)
    assert code_arg.schedule.start == _TEMPORARY_START
    assert code_arg.schedule.end == _TEMPORARY_END


async def test_add_code_service_validation_before_refresh(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Test date validation runs before the access code refresh."""
    mock_schlage.get_access_codes.side_effect = SchlageError("API error")

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": "1234",
                "start_datetime": _TEMPORARY_START.isoformat(),
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_temporary_dates_required"
    mock_schlage.get_access_codes.assert_not_called()


@pytest.mark.parametrize(
    ("service_data", "match", "translation_key"),
    [
        pytest.param(
            {"start_datetime": _TEMPORARY_START.isoformat()},
            "Both start and end datetimes must be provided",
            "schlage_temporary_dates_required",
            id="start_without_end",
        ),
        pytest.param(
            {"end_datetime": _TEMPORARY_END.isoformat()},
            "Both start and end datetimes must be provided",
            "schlage_temporary_dates_required",
            id="end_without_start",
        ),
        pytest.param(
            {
                "start_datetime": _LATER_TEMPORARY_START.isoformat(),
                "end_datetime": _TEMPORARY_END.isoformat(),
            },
            "Start datetime must be before end datetime",
            "schlage_start_after_end",
            id="start_after_end",
        ),
        pytest.param(
            {
                "start_datetime": _TEMPORARY_START.isoformat(),
                "end_datetime": _TEMPORARY_START.isoformat(),
            },
            "Start datetime must be before end datetime",
            "schlage_start_after_end",
            id="start_equals_end",
        ),
        pytest.param(
            {
                "start_datetime": datetime(
                    2026, 11, 1, 1, 15, 0, tzinfo=ZoneInfo("America/New_York"), fold=1
                ),
                "end_datetime": datetime(
                    2026, 11, 1, 1, 45, 0, tzinfo=ZoneInfo("America/New_York"), fold=0
                ),
            },
            "Start datetime must be before end datetime",
            "schlage_start_after_end",
            id="start_after_end_across_dst_fold",
        ),
    ],
)
async def test_add_code_service_invalid_datetime(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    service_data: dict[str, str | datetime],
    match: str,
    translation_key: str,
) -> None:
    """Test add_code service rejects invalid datetime combinations."""
    with pytest.raises(ServiceValidationError, match=match) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "test_user",
                "code": "1234",
                **service_data,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key


@pytest.mark.parametrize(
    ("start_input", "end_input", "expected_start", "expected_end"),
    [
        pytest.param(
            "2026-01-15T08:00:00",
            "2026-01-15T18:00:00",
            datetime(2026, 1, 15, 8, 0, 0),
            datetime(2026, 1, 15, 18, 0, 0),
            id="naive_est",
        ),
        pytest.param(
            "2026-09-01T08:00:00",
            "2026-09-01T18:00:00",
            datetime(2026, 9, 1, 8, 0, 0),
            datetime(2026, 9, 1, 18, 0, 0),
            id="naive_edt",
        ),
        pytest.param(
            "2026-01-15T13:00:00+00:00",
            "2026-01-15T23:00:00+00:00",
            datetime(2026, 1, 15, 8, 0, 0),
            datetime(2026, 1, 15, 18, 0, 0),
            id="utc_est",
        ),
        pytest.param(
            "2026-09-01T12:00:00+00:00",
            "2026-09-01T22:00:00+00:00",
            datetime(2026, 9, 1, 8, 0, 0),
            datetime(2026, 9, 1, 18, 0, 0),
            id="utc_edt",
        ),
        pytest.param(
            "2026-03-07T20:00:00+00:00",
            "2026-03-09T15:00:00+00:00",
            datetime(2026, 3, 7, 15, 0, 0),
            datetime(2026, 3, 9, 11, 0, 0),
            id="utc_straddling_spring_forward",
        ),
        pytest.param(
            "2026-11-01T04:30:00+00:00",
            "2026-11-01T07:30:00+00:00",
            datetime(2026, 11, 1, 0, 30, 0),
            datetime(2026, 11, 1, 2, 30, 0),
            id="utc_straddling_fall_back",
        ),
    ],
)
async def test_add_code_service_temporary_pin_non_utc_timezone(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    start_input: str,
    end_input: str,
    expected_start: datetime,
    expected_end: datetime,
) -> None:
    """Test add_code service converts datetimes to lock-local time."""
    await hass.config.async_set_time_zone("America/New_York")
    mock_schlage.get_access_codes.return_value = []

    await hass.services.async_call(
        DOMAIN,
        SchlageService.ADD_CODE,
        service_data={
            "entity_id": "lock.vault_door",
            "name": "temp_user",
            "code": "1234",
            "start_datetime": start_input,
            "end_datetime": end_input,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_schlage.add_access_code.assert_called_once()
    _, code_arg = mock_schlage.add_access_code.call_args[0]
    assert isinstance(code_arg.schedule, TemporarySchedule)
    assert code_arg.schedule.start == expected_start
    assert code_arg.schedule.end == expected_end


@pytest.mark.parametrize(
    ("start_input", "end_input"),
    [
        pytest.param(
            datetime(2026, 11, 1, 5, 30, 0, tzinfo=UTC).isoformat(),
            datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC).isoformat(),
            id="utc_ambiguous_fall_back",
        ),
        pytest.param(
            "2026-11-01T01:30:00",
            "2026-11-01T12:00:00",
            id="naive_ambiguous_fall_back",
        ),
        pytest.param(
            "2026-03-08T02:30:00",
            "2026-03-08T18:00:00",
            id="naive_nonexistent_spring_forward",
        ),
        pytest.param(
            "2026-03-08T02:30:00",
            "2026-03-08T03:15:00",
            id="naive_nonexistent_spring_forward_before_end",
        ),
    ],
)
async def test_add_code_service_temporary_pin_invalid_dst(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    start_input: str,
    end_input: str,
) -> None:
    """Test add_code service rejects ambiguous or nonexistent DST transition times."""
    await hass.config.async_set_time_zone("America/New_York")

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SchlageService.ADD_CODE,
            service_data={
                "entity_id": "lock.vault_door",
                "name": "temp_user",
                "code": "1234",
                "start_datetime": start_input,
                "end_datetime": end_input,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_invalid_schedule_timezone"
    mock_schlage.get_access_codes.assert_not_called()


_CODE_SERVICES = pytest.mark.parametrize(
    ("service", "service_data", "returns_response"),
    [
        pytest.param(
            SchlageService.ADD_CODE,
            {"name": "test_user", "code": "1234"},
            False,
            id="add_code",
        ),
        pytest.param(
            SchlageService.DELETE_CODE, {"name": "test_user"}, False, id="delete_code"
        ),
        pytest.param(SchlageService.GET_CODES, {}, True, id="get_codes"),
    ],
)


@_CODE_SERVICES
@pytest.mark.usefixtures("mock_added_config_entry")
async def test_code_services_require_admin(
    hass: HomeAssistant,
    mock_schlage: Mock,
    hass_read_only_user: MockUser,
    service: SchlageService,
    service_data: dict[str, str],
    returns_response: bool,
) -> None:
    """Test PIN code services reject a non-admin user who can control the lock."""
    hass_read_only_user.mock_policy({"entities": {"all": {"control": True}}})

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"entity_id": "lock.vault_door", **service_data},
            blocking=True,
            return_response=returns_response,
            context=Context(user_id=hass_read_only_user.id),
        )
    mock_schlage.get_access_codes.assert_not_called()


@_CODE_SERVICES
@pytest.mark.usefixtures("mock_added_config_entry")
async def test_code_services_allow_admin(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    hass_admin_user: MockUser,
    service: SchlageService,
    service_data: dict[str, str],
    returns_response: bool,
) -> None:
    """Test PIN code services accept an admin user."""
    mock_schlage.get_access_codes.return_value = []

    await hass.services.async_call(
        DOMAIN,
        service,
        {"entity_id": "lock.vault_door", **service_data},
        blocking=True,
        return_response=returns_response,
        context=Context(user_id=hass_admin_user.id),
    )
    mock_schlage.get_access_codes.assert_called_once_with(mock_lock)
