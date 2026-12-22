"""Tests for the timer list that keeps its timers across restarts."""

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components import automation
from homeassistant.components.timer_list import (
    RestoreTimerListEntity,
    TimerListEvent,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.components.timer_list.const import DATA_COMPONENT
from homeassistant.const import CONF_PLATFORM, CONF_TARGET, TargetKey
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import create_mock_platform

TEST_ENTITY_ID = "timer_list.kitchen_timers"
NOW = "2026-11-25T12:00:00+00:00"


class KitchenTimerList(RestoreTimerListEntity):
    """A restoring timer list as an integration would define one."""

    _attr_name = "Kitchen timers"
    _attr_unique_id = "kitchen_timers"


def _stored(timer_id: str, status: str, **fields: Any) -> dict[str, Any]:
    """Return a stored timer created ten minutes before ``NOW``."""
    return {
        "timer_id": timer_id,
        "name": timer_id,
        "status": status,
        "created_duration": 900.0,
        "created_at": "2026-11-25T11:50:00+00:00",
        "total_duration": 900.0,
        "finishes_at": None,
        "paused_remaining": None,
        "ended_at": None,
    } | fields


async def _setup(
    hass: HomeAssistant, timers: list[dict[str, Any]]
) -> tuple[KitchenTimerList, list[TimerListEvent]]:
    """Set up the timer list with stored timers and record its events."""
    mock_restore_cache_with_extra_data(
        hass, [(State(TEST_ENTITY_ID, "1"), {"timers": timers})]
    )
    entity = KitchenTimerList()
    # Before setup, so that anything restoring emits is recorded too
    events: list[TimerListEvent] = []
    entity.async_subscribe_updates(events.append)
    await create_mock_platform(hass, [entity])
    return entity, events


@pytest.mark.freeze_time(NOW)
async def test_restore_timers(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test running and archived timers are restored, and still finish."""
    entity, events = await _setup(
        hass,
        [
            _stored("active", "active", finishes_at="2026-11-25T12:05:00+00:00"),
            _stored("paused", "paused", paused_remaining=120.0),
            _stored("cancelled", "cancelled", ended_at="2026-11-25T11:55:00+00:00"),
        ],
    )

    assert hass.states.get(TEST_ENTITY_ID).state == "1"
    timers = {timer.timer_id: timer for timer in entity.timers}
    assert timers["active"].status == TimerStatus.ACTIVE
    assert timers["active"].remaining_at(dt_util.utcnow()) == timedelta(minutes=5)
    assert timers["paused"].status == TimerStatus.PAUSED
    assert timers["paused"].paused_remaining == timedelta(minutes=2)
    assert timers["cancelled"].status == TimerStatus.CANCELLED
    assert events == []

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [(event.event_type, event.item.timer_id) for event in events] == [
        (TimerListEventType.FINISHED, "active")
    ]
    assert hass.states.get(TEST_ENTITY_ID).state == "0"


@pytest.mark.freeze_time(NOW)
async def test_restore_overdue_timer(hass: HomeAssistant) -> None:
    """Test a timer that ran out long ago is archived without an event."""
    entity, events = await _setup(
        hass,
        [
            _stored(
                "overdue",
                "active",
                created_at="2026-11-25T11:20:00+00:00",
                finishes_at="2026-11-25T11:44:59+00:00",
            )
        ],
    )

    assert hass.states.get(TEST_ENTITY_ID).state == "0"
    (timer,) = entity.timers
    assert timer.status == TimerStatus.FINISHED
    assert timer.finishes_at is None
    # When it ran out, not when it was restored
    assert timer.ended_at == dt_util.parse_datetime("2026-11-25T11:44:59+00:00")
    assert events == []


@pytest.mark.freeze_time(NOW)
async def test_restore_timer_that_ran_out_a_while_ago(hass: HomeAssistant) -> None:
    """Test a timer that ran out within LATE_FINISH finishes late, with its event."""
    entity, events = await _setup(
        hass,
        [_stored("late", "active", finishes_at="2026-11-25T11:45:00+00:00")],
    )
    await hass.async_block_till_done()

    assert [(event.event_type, event.item.timer_id) for event in events] == [
        (TimerListEventType.FINISHED, "late")
    ]
    (timer,) = entity.timers
    assert timer.status == TimerStatus.FINISHED
    # When it ran out, not when it finished late
    assert timer.ended_at == dt_util.parse_datetime("2026-11-25T11:45:00+00:00")
    assert hass.states.get(TEST_ENTITY_ID).state == "0"


@pytest.mark.freeze_time(NOW)
async def test_restore_skips_invalid_timers(hass: HomeAssistant) -> None:
    """Test stored timers that cannot be read are left out."""
    entity, _ = await _setup(
        hass,
        [
            {"timer_id": "incomplete"},
            _stored("bad_status", "ringing"),
            _stored("bad_date", "paused", created_at="yesterday"),
            _stored("paused", "paused", paused_remaining=60.0),
        ],
    )

    assert [timer.timer_id for timer in entity.timers] == ["paused"]


@pytest.mark.freeze_time(NOW)
async def test_stored_data_round_trip(hass: HomeAssistant) -> None:
    """Test the stored timers are what is restored."""
    stored = [
        _stored("active", "active", finishes_at="2026-11-25T12:05:00+00:00"),
        _stored("paused", "paused", paused_remaining=120.5),
        _stored("finished", "finished", ended_at="2026-11-25T11:59:00+00:00"),
    ]
    entity, _ = await _setup(hass, stored)

    assert entity.extra_restore_state_data.as_dict() == {"timers": stored}


async def test_nothing_stored(hass: HomeAssistant) -> None:
    """Test a timer list without stored timers starts empty."""
    entity = KitchenTimerList()
    await create_mock_platform(hass, [entity])

    assert hass.data[DATA_COMPONENT].get_entity(TEST_ENTITY_ID) is entity
    assert entity.timers == []
    assert hass.states.get(TEST_ENTITY_ID).state == "0"


@pytest.mark.freeze_time(NOW)
async def test_restore_timer_that_just_ran_out(hass: HomeAssistant) -> None:
    """Test a timer that ran out a moment ago, as in a reload, finishes normally."""
    entity, events = await _setup(
        hass,
        [_stored("just", "active", finishes_at="2026-11-25T11:59:30+00:00")],
    )
    await hass.async_block_till_done()

    assert [(event.event_type, event.item.timer_id) for event in events] == [
        (TimerListEventType.FINISHED, "just")
    ]
    (timer,) = entity.timers
    assert timer.status == TimerStatus.FINISHED
    assert hass.states.get(TEST_ENTITY_ID).state == "0"


@pytest.mark.freeze_time(NOW)
@pytest.mark.parametrize(
    "finishes_at",
    [
        pytest.param("2026-11-25T11:59:30+00:00", id="ran_out_before_startup"),
        pytest.param("2026-11-25T12:00:10+00:00", id="runs_out_during_startup"),
    ],
)
async def test_finish_during_startup_triggers_automation(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, finishes_at: str
) -> None:
    """Test a timer finishes only once automations are listening at startup."""
    service_calls = async_mock_service(hass, "test", "automation")
    hass.set_state(CoreState.not_running)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "triggers": [
                    {
                        CONF_PLATFORM: "timer_list.timer_finished",
                        CONF_TARGET: {TargetKey.ENTITY_ID: TEST_ENTITY_ID},
                    }
                ],
                "action": {
                    "service": "test.automation",
                    "data": {"timer_id": "{{ trigger.timer.timer_id }}"},
                },
            }
        },
    )
    entity, events = await _setup(
        hass, [_stored("late", "active", finishes_at=finishes_at)]
    )
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert events == []
    (timer,) = entity.timers
    assert timer.status == TimerStatus.ACTIVE

    await hass.async_start()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [(event.event_type, event.item.timer_id) for event in events] == [
        (TimerListEventType.FINISHED, "late")
    ]
    assert [service_call.data for service_call in service_calls] == [
        {"timer_id": "late"}
    ]
    assert timer.ended_at == dt_util.parse_datetime(finishes_at)


@pytest.mark.freeze_time(NOW)
async def test_removed_during_startup(hass: HomeAssistant) -> None:
    """Test a list removed before startup is done finishes nothing."""
    hass.set_state(CoreState.not_running)
    entity, events = await _setup(
        hass, [_stored("late", "active", finishes_at="2026-11-25T11:59:30+00:00")]
    )
    await entity.async_remove()

    await hass.async_start()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert events == []


@pytest.mark.freeze_time(NOW)
async def test_late_limit_passed_during_startup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a timer that passes LATE_FINISH during startup is archived silently."""
    hass.set_state(CoreState.not_running)
    entity, events = await _setup(
        hass, [_stored("late", "active", finishes_at="2026-11-25T11:45:10+00:00")]
    )
    assert hass.states.get(TEST_ENTITY_ID).state == "1"
    freezer.tick(timedelta(seconds=20))

    await hass.async_start()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert events == []
    assert hass.states.get(TEST_ENTITY_ID).state == "0"
    (timer,) = entity.timers
    assert timer.status == TimerStatus.FINISHED
    assert timer.ended_at == dt_util.parse_datetime("2026-11-25T11:45:10+00:00")
