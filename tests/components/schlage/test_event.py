"""Tests for Schlage lock activity events."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
from pyschlage.exceptions import Error as SchlageError
from pyschlage.log import LockLog
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.components.common import arm_trigger

from homeassistant.components.schlage.const import UPDATE_INTERVAL
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant
from homeassistant.helpers.event import async_track_state_change_event

from . import MockSchlageConfigEntry

ENTITY_ID = "event.vault_door_activity"
OCCURRED_AT = datetime(2026, 12, 4, 20, 3, tzinfo=UTC)


@pytest.fixture
async def activity_events(hass: HomeAssistant) -> list[Event[EventStateChangedData]]:
    """Collect every state transition from the activity entity."""
    events: list[Event[EventStateChangedData]] = []
    async_track_state_change_event(hass, ENTITY_ID, events.append)
    return events


@pytest.fixture
def poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> Callable[[], Awaitable[None]]:
    """Advance to the next regular cloud poll."""

    async def _poll() -> None:
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    return _poll


def _log(event_code: int, seconds: int = 0, **kwargs: str | int) -> LockLog:
    """Create an entry through the pinned library's actual JSON parser."""
    return LockLog.from_json(
        {
            "createdAt": (OCCURRED_AT + timedelta(seconds=seconds)).isoformat(),
            "message": {"eventCode": event_code, "action": 1, **kwargs},
        }
    )


async def test_batch_and_repeated_polls(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    activity_events: list[Event[EventStateChangedData]],
) -> None:
    """A quick unlock and relock both trigger automations, with no state change."""
    mock_lock.is_locked = True
    await poll()
    activity_events.clear()
    calls: list[str] = []
    await arm_trigger(
        hass,
        "event.received",
        {"event_type": ["locked", "unlocked"]},
        {"entity_id": ENTITY_ID},
        calls,
    )
    mock_lock.logs.reset_mock()
    mock_lock.logs.return_value = [_log(5, 1), _log(2, keypadUuid="private-code-id")]
    await poll()

    assert calls == [ENTITY_ID, ENTITY_ID]
    assert [e.data["new_state"].attributes["event_type"] for e in activity_events] == [
        "unlocked",
        "locked",
    ]
    assert [e.data["new_state"].attributes["source"] for e in activity_events] == [
        "keypad",
        "one_touch",
    ]
    assert activity_events[0].data["new_state"].attributes["occurred_at"] == (
        OCCURRED_AT.isoformat()
    )
    assert "private-code-id" not in str(activity_events)
    assert hass.states.get("lock.vault_door").state == "locked"
    mock_lock.logs.assert_called_once_with()

    await poll()
    assert calls == [ENTITY_ID, ENTITY_ID]
    assert len(activity_events) == 2


@pytest.mark.parametrize("initial_error", [None, SchlageError("History unavailable")])
async def test_initial_baseline_and_reload(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    initial_error: SchlageError | None,
) -> None:
    """The first successful history read and reload never replay history."""
    mock_lock.logs.return_value = [_log(2)]
    mock_lock.logs.side_effect = initial_error
    config_entry = await mock_add_config_entry()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    mock_lock.logs.side_effect = None
    await poll()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    mock_lock.logs.return_value = [_log(2), _log(5, 1)]
    await poll()
    previous_state = hass.states.get(ENTITY_ID).state
    assert previous_state != STATE_UNKNOWN

    calls: list[str] = []
    await arm_trigger(
        hass,
        "event.received",
        {"event_type": ["locked", "unlocked"]},
        {"entity_id": ENTITY_ID},
        calls,
    )
    # Activity accumulated while unloaded is part of the new baseline.
    mock_lock.logs.return_value = [_log(2), _log(5, 1), _log(2, 2)]
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    await poll()
    assert hass.states.get(ENTITY_ID).state == previous_state
    assert calls == []


async def test_log_failure_and_recovery(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    activity_events: list[Event[EventStateChangedData]],
) -> None:
    """Cached history on failure neither emits nor consumes new activity."""
    mock_lock.logs.return_value = [_log(2)]
    await poll()
    activity_events.clear()

    mock_lock.logs.side_effect = SchlageError("History unavailable")
    await poll()
    assert activity_events == []
    assert not mock_added_config_entry.runtime_data.data["test"].logs_fetched

    mock_lock.logs.side_effect = None
    mock_lock.logs.return_value = [_log(2), _log(5, 1)]
    await poll()
    assert len(activity_events) == 1
    assert activity_events[0].data["new_state"].attributes["event_type"] == "locked"


async def test_equal_timestamps_and_late_entries(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    activity_events: list[Event[EventStateChangedData]],
) -> None:
    """Equal times, repeated identical entries and older arrivals remain distinct."""
    mock_lock.logs.return_value = [_log(2), _log(5), _log(2)]
    await poll()
    assert [e.data["new_state"].attributes["event_type"] for e in activity_events] == [
        "unlocked",
        "locked",
        "unlocked",
    ]
    assert len({e.data["new_state"].state for e in activity_events}) == 3
    activity_events.clear()

    mock_lock.logs.return_value = [_log(5), _log(2), _log(2)]
    await poll()
    assert activity_events == []

    mock_lock.logs.return_value = [_log(2), _log(5), _log(2), _log(3, -5)]
    await poll()
    assert len(activity_events) == 1
    assert activity_events[0].data["new_state"].attributes["source"] == "thumbturn"

    # A shrinking history window must not forget identities that can reappear.
    mock_lock.logs.return_value = []
    await poll()
    mock_lock.logs.return_value = [_log(2), _log(3, -5)]
    await poll()
    assert len(activity_events) == 1


async def test_expired_history_does_not_replay(
    poll: Callable[[], Awaitable[None]],
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    activity_events: list[Event[EventStateChangedData]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expire the entire boundary timestamp while accepting recent late entries."""
    monkeypatch.setattr(
        "homeassistant.components.schlage.event._MAX_SEEN_IDENTITIES", 3
    )
    entries = [_log(2), _log(5), _log(2, 10), _log(5, 20)]
    mock_lock.logs.return_value = entries
    await poll()
    assert len(activity_events) == 4
    activity_events.clear()

    mock_lock.logs.return_value = [*entries, _log(3, -1), _log(3), _log(3, 5)]
    await poll()
    assert len(activity_events) == 1
    assert (
        activity_events[0].data["new_state"].attributes["occurred_at"]
        == (OCCURRED_AT + timedelta(seconds=5)).isoformat()
    )

    await poll()
    assert len(activity_events) == 1


@pytest.mark.parametrize(
    ("code", "event_type", "source"),
    [
        (1, "locked", "keypad"),
        (2, "unlocked", "keypad"),
        (3, "locked", "thumbturn"),
        (4, "unlocked", "thumbturn"),
        (5, "locked", "one_touch"),
        (6, "locked", "mobile_device"),
        (7, "unlocked", "mobile_device"),
        (8, "locked", "time"),
        (9, "unlocked", "time"),
        (25, "locked", "remote"),
        (26, "unlocked", "remote"),
        (47, "locked", "scheduled_locking"),
        (52, "unlocked", "apple_key"),
        (53, "locked", "apple_key"),
        (59, "locked", "uwb"),
        (60, "unlocked", "uwb"),
        (68, "unlocked", "inside_push_button"),
        (69, "locked", "inside_push_button"),
        (70, "unlocked", "inside_lever"),
        (74, "locked", "key_fob"),
        (75, "unlocked", "key_fob"),
        (76, "unlocked", "mechanical_key"),
        (81, "locked", "linked_lock"),
        (82, "unlocked", "linked_lock"),
    ],
)
async def test_activity_classification(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    code: int,
    event_type: str,
    source: str,
) -> None:
    """Classify the supported numeric codes without parsing display messages."""
    mock_lock.logs.return_value = [_log(code)]
    await poll()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["event_type"] == event_type
    assert state.attributes["source"] == source


async def test_ignore_unrelated_activity(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Reads, clears, unknown codes and non-bolt activity do not trigger events."""
    mock_lock.logs.return_value = [
        _log(2, action=0),
        _log(2, action=4),
        _log(10),
        _log(14),
        _log(999),
        LockLog.from_json(
            {"createdAt": OCCURRED_AT.isoformat(), "message": "RESET_LOGS"}
        ),
    ]
    await poll()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


async def test_history_when_lock_disconnected(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """A disconnect does not hide activity already received by the cloud."""
    mock_lock.connected = False
    mock_lock.logs.return_value = [_log(2)]
    await poll()
    assert hass.states.get(ENTITY_ID).attributes["event_type"] == "unlocked"


async def test_coordinator_failure_and_recovery(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_schlage: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """New entries trigger automations on the first successful poll after failure."""
    mock_lock.logs.return_value = [_log(2)]
    await poll()
    calls: list[str] = []
    await arm_trigger(
        hass,
        "event.received",
        {"event_type": ["locked", "unlocked"]},
        {"entity_id": ENTITY_ID},
        calls,
    )

    mock_schlage.locks.side_effect = SchlageError("Cloud unavailable")
    await poll()
    assert hass.states.get(ENTITY_ID).state == "unavailable"
    assert calls == []

    mock_schlage.locks.side_effect = None
    mock_lock.logs.return_value = [_log(2), _log(5, 1), _log(2, 2)]
    await poll()
    assert calls == [ENTITY_ID, ENTITY_ID]
    assert hass.states.get(ENTITY_ID).attributes["event_type"] == "unlocked"

    await poll()
    assert calls == [ENTITY_ID, ENTITY_ID]


async def test_activity_without_action(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
) -> None:
    """Recognize older payloads that provide an event code without an action."""
    mock_lock.logs.return_value = [
        LockLog.from_json(
            {"createdAt": OCCURRED_AT.isoformat(), "message": {"eventCode": 2}}
        )
    ]
    await poll()
    assert hass.states.get(ENTITY_ID).attributes["event_type"] == "unlocked"


async def test_distinct_access_codes_at_same_time(
    poll: Callable[[], Awaitable[None]],
    hass: HomeAssistant,
    mock_lock: Mock,
    mock_added_config_entry: MockSchlageConfigEntry,
    activity_events: list[Event[EventStateChangedData]],
) -> None:
    """Identity includes accessor metadata without publishing it to automations."""
    mock_lock.logs.return_value = [_log(2, keypadUuid="code-a")]
    await poll()
    activity_events.clear()

    mock_lock.logs.return_value = [_log(2, keypadUuid="code-b")]
    await poll()
    assert len(activity_events) == 1
    assert "code-b" not in str(activity_events)
