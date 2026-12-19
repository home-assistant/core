"""Test recovery of Schlage lock transitions."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
from pyschlage.exceptions import Error as SchlageError
from pyschlage.log import LockLog
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.schlage.const import EVENT_LOCK_ACTIVITY, UPDATE_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import MockSchlageConfigEntry

ENTITY_ID = "lock.vault_door"


@pytest.fixture
async def poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> Callable[[], Awaitable[None]]:
    """Advance to the next regular poll."""

    async def _poll() -> None:
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    return _poll


def _log(code: int, seconds: int, action: int = 2) -> LockLog:
    """Create a cloud history entry using the real parser."""
    return LockLog.from_json(
        {
            "createdAt": (dt_util.utcnow() + timedelta(seconds=seconds)).isoformat(),
            "message": {"eventCode": code, "action": action},
        }
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_missed_pair_in_activity_and_automation(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    mock_lock: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    poll: Callable[[], Awaitable[None]],
) -> None:
    """Show both events under the lock and run an automation for each."""
    assert await async_setup_component(hass, "logbook", {})
    calls = async_mock_service(hass, "test", "record")
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "triggers": [
                        {
                            "trigger": "event",
                            "event_type": str(EVENT_LOCK_ACTIVITY),
                            "event_data": {"entity_id": ENTITY_ID},
                        }
                    ],
                    "actions": [
                        {
                            "action": "test.record",
                            "data": {
                                "activity": "{{ trigger.event.data.event_type }}",
                                "source": "{{ trigger.event.data.source }}",
                            },
                        }
                    ],
                    "mode": "queued",
                }
            ]
        },
    )
    mock_lock.is_locked = True
    await mock_add_config_entry()
    start = dt_util.utcnow() + timedelta(seconds=1)
    last_changed = hass.states.get(ENTITY_ID).last_changed
    mock_lock.logs.return_value = [_log(3, 6), _log(4, 5)]
    await poll()
    assert [call.data for call in calls] == [
        {"activity": "unlocked", "source": "thumbturn"},
        {"activity": "locked", "source": "thumbturn"},
    ]
    assert hass.states.get(ENTITY_ID).state == "locked"
    assert hass.states.get(ENTITY_ID).last_changed == last_changed
    await poll()
    assert len(calls) == 2

    await async_wait_recording_done(hass)
    client = await hass_ws_client()
    entry = entity_registry.async_get(ENTITY_ID)
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": start.isoformat(),
            "device_ids": [entry.device_id],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert [
        (row["entity_id"], row["name"], row["state"]) for row in response["result"]
    ] == [(ENTITY_ID, "Vault Door", "unlocked"), (ENTITY_ID, "Vault Door", "locked")]


@pytest.mark.parametrize(
    ("initial_codes", "final_locked", "expected"),
    [
        ([4], False, []),
        ([4, 3, 4], False, ["unlocked", "locked"]),
        ([4, 3], True, ["unlocked", "locked"]),
        ([4], True, []),
    ],
)
async def test_reconcile_with_observed_lock_state(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    poll: Callable[[], Awaitable[None]],
    initial_codes: list[int],
    final_locked: bool,
    expected: list[str],
) -> None:
    """Report only transitions the regular state snapshot missed."""
    events = async_capture_events(hass, EVENT_LOCK_ACTIVITY)
    mock_lock.is_locked = True
    mock_lock.logs.return_value = [_log(4, -2), _log(3, -1)]
    await mock_add_config_entry()
    mock_lock.is_locked = final_locked
    mock_lock.logs.return_value += [
        _log(code, index) for index, code in enumerate(initial_codes, start=1)
    ]
    await poll()
    assert [event.data["event_type"] for event in events] == expected


async def test_history_recovers_after_fetch_error(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    poll: Callable[[], Awaitable[None]],
) -> None:
    """Recover a recent pair after the cloud fails to return history once."""
    events = async_capture_events(hass, EVENT_LOCK_ACTIVITY)
    mock_lock.is_locked = True
    await mock_add_config_entry()
    logs = [_log(4, 1), _log(3, 2)]
    mock_lock.logs.side_effect = SchlageError("History unavailable")
    await poll()
    assert not events

    mock_lock.logs.side_effect = None
    mock_lock.logs.return_value = logs
    await poll()
    assert [event.data["event_type"] for event in events] == ["unlocked", "locked"]


async def test_history_ignores_non_activity(
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    poll: Callable[[], Awaitable[None]],
) -> None:
    """Ignore reads, clears and unrelated codes even when they arrive together."""
    events = async_capture_events(hass, EVENT_LOCK_ACTIVITY)
    mock_lock.is_locked = True
    await mock_add_config_entry()
    mock_lock.logs.return_value = [
        _log(4, 1, action=0),
        _log(3, 2, action=4),
        _log(10, 3),
        _log(999, 4),
    ]
    await poll()
    assert not events


async def test_history_ignores_stale_transitions(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lock: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    poll: Callable[[], Awaitable[None]],
) -> None:
    """Avoid running automations for old entries that only just appeared."""
    events = async_capture_events(hass, EVENT_LOCK_ACTIVITY)
    mock_lock.is_locked = True
    await mock_add_config_entry()
    mock_lock.logs.return_value = [_log(4, 1), _log(3, 2)]
    freezer.tick(4 * UPDATE_INTERVAL)
    await poll()
    assert not events
