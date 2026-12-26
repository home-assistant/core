"""Tests for the Alexa Devices timer list platform."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from aioamazondevices.const.schedules import TIMER_STATUS_PAUSED, TIMER_STATUS_RUNNING
from aioamazondevices.structures import AmazonTimer
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.timer_list import (
    DOMAIN as TIMER_LIST_DOMAIN,
    TimerListEventType,
    TimerListService,
    async_get_timer_list_entity,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .const import (
    TEST_DEVICE_1_SN,
    TEST_TIMER_PAUSED_ID,
    TEST_TIMER_RUNNING_ID,
    TEST_TIMERS,
)

ENTITY_ID = "timer_list.echo_test_timers"
ATTR_TIMER_ID = "timer_id"
ATTR_DURATION = "duration"

# Pin the clock before the running fixture's 07:10 deadline so it stays active;
# tests covering a finish move past it explicitly.
pytestmark = pytest.mark.freeze_time("2023-10-01 07:05:00+00:00")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch(
        "homeassistant.components.alexa_devices.PLATFORMS", [Platform.TIMER_LIST]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_timer_list_state(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the timer list state counts the running timers."""
    await setup_integration(hass, mock_config_entry)

    # One running and one paused timer -> one active
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "1"


async def test_timer_list_pushed_events(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test timer changes pushed by the Amazon API are mirrored as events."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    # The two already-running timers arrive as the initial snapshot
    msg = await ws_client.receive_json()
    assert msg["event"]["type"] == "timers"
    assert {timer["timer_id"] for timer in msg["event"]["timers"]} == {
        TEST_TIMER_RUNNING_ID,
        TEST_TIMER_PAUSED_ID,
    }

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # Cumulative state the Amazon API reports, mutated step by step
    timers = deepcopy(TEST_TIMERS)
    running = timers[TEST_DEVICE_1_SN][0]

    # Pause the running timer
    running.status = TIMER_STATUS_PAUSED
    running.finishes_at = None
    running.remaining_duration = 60
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "paused"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"

    # Resume the timer
    running.status = TIMER_STATUS_RUNNING
    running.finishes_at = TEST_TIMERS[TEST_DEVICE_1_SN][0].finishes_at
    running.remaining_duration = None
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "unpaused"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID

    # Add five minutes to the running timer
    running.finishes_at = running.finishes_at.replace(minute=15)
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "time_changed"
    assert msg["event"]["delta"] == 300.0

    # A new timer appears
    timers[TEST_DEVICE_1_SN].append(
        AmazonTimer(
            id="timer_new_id",
            status=TIMER_STATUS_RUNNING,
            label="Tea",
            original_duration=180,
            created_at=running.created_at,
            finishes_at=running.finishes_at,
            remaining_duration=None,
        )
    )
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "created"
    assert msg["event"]["timer"]["timer_id"] == "timer_new_id"

    # Amazon drops finished and cancelled timers, surfaced as removed
    await event_handler({TEST_DEVICE_1_SN: []})
    removed = [
        (await ws_client.receive_json())["event"]["event_type"] for _ in range(3)
    ]
    assert removed == ["removed", "removed", "removed"]

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"


async def test_timer_list_not_created_without_notifications(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test no timer list is created for a device without notification support."""
    device = deepcopy(mock_amazon_devices_client.get_devices_data.return_value)
    device[TEST_DEVICE_1_SN].notifications_supported = False
    mock_amazon_devices_client.get_devices_data.return_value = device

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize(
    ("service", "data", "method", "expected_args"),
    [
        pytest.param(
            TimerListService.PAUSE_TIMER,
            {ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID},
            "pause_timer",
            (TEST_TIMER_RUNNING_ID,),
            id="pause",
        ),
        pytest.param(
            TimerListService.UNPAUSE_TIMER,
            {ATTR_TIMER_ID: TEST_TIMER_PAUSED_ID},
            "resume_timer",
            (TEST_TIMER_PAUSED_ID,),
            id="unpause",
        ),
        pytest.param(
            TimerListService.ADD_TIME,
            {ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID, ATTR_DURATION: {"seconds": 30}},
            "change_timer",
            (TEST_TIMER_RUNNING_ID, timedelta(seconds=30)),
            id="add_time",
        ),
        pytest.param(
            TimerListService.SUBTRACT_TIME,
            {ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID, ATTR_DURATION: {"seconds": 15}},
            "change_timer",
            (TEST_TIMER_RUNNING_ID, timedelta(seconds=-15)),
            id="subtract_time",
        ),
    ],
)
async def test_timer_controls(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: TimerListService,
    data: dict[str, Any],
    method: str,
    expected_args: tuple[Any, ...],
) -> None:
    """Test timer control actions are forwarded to the library."""
    await setup_integration(hass, mock_config_entry)

    mock_amazon_devices_client.sync_notifications.reset_mock()

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )

    getattr(mock_amazon_devices_client, method).assert_awaited_once_with(*expected_args)
    # Commands are fire-and-forget; the event arrives on the next push, not a sync
    mock_amazon_devices_client.sync_notifications.assert_not_called()


@pytest.mark.parametrize(
    ("service", "timer_id", "method"),
    [
        pytest.param(
            TimerListService.PAUSE_TIMER,
            TEST_TIMER_PAUSED_ID,
            "pause_timer",
            id="pause",
        ),
        pytest.param(
            TimerListService.UNPAUSE_TIMER,
            TEST_TIMER_RUNNING_ID,
            "resume_timer",
            id="unpause",
        ),
    ],
)
async def test_timer_control_noop_on_wrong_status(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: TimerListService,
    timer_id: str,
    method: str,
) -> None:
    """Test pausing a paused timer (or resuming a running one) does nothing."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: timer_id},
        blocking=True,
    )

    getattr(mock_amazon_devices_client, method).assert_not_awaited()


async def test_timer_control_unknown_timer(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test controlling an unknown timer raises and never calls the library."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            TIMER_LIST_DOMAIN,
            TimerListService.PAUSE_TIMER,
            {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: "does_not_exist"},
            blocking=True,
        )

    mock_amazon_devices_client.pause_timer.assert_not_awaited()


async def test_timer_cancel(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cancelling deletes the timer and reports it as cancelled."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.CANCEL_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID},
        blocking=True,
    )

    mock_amazon_devices_client.delete_timer.assert_awaited_once_with(
        TEST_TIMER_RUNNING_ID
    )

    # Amazon drops the deleted timer on the next push; its disappearance is
    # reported as cancelled, not removed.
    without_running = deepcopy(TEST_TIMERS)
    without_running[TEST_DEVICE_1_SN] = [without_running[TEST_DEVICE_1_SN][1]]
    await event_handler(without_running)

    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "cancelled"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID
    assert msg["event"]["timer"]["ended_at"] is not None

    # The running timer is gone, leaving no active timers
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"


async def test_timer_cancel_repeat_is_noop(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cancelling an already-cancelled timer does nothing and does not raise."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.CANCEL_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID},
        blocking=True,
    )
    mock_amazon_devices_client.delete_timer.assert_awaited_once_with(
        TEST_TIMER_RUNNING_ID
    )
    mock_amazon_devices_client.delete_timer.reset_mock()

    # The timer has not yet dropped from a push, so a second cancel is a no-op
    # rather than raising timer_not_found.
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.CANCEL_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID},
        blocking=True,
    )
    mock_amazon_devices_client.delete_timer.assert_not_awaited()


async def test_timer_cancel_concurrent_is_safe(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test overlapping cancels of the same timer serialize without raising."""
    await setup_integration(hass, mock_config_entry)

    entity = async_get_timer_list_entity(hass, ENTITY_ID)
    assert entity is not None

    # Yield control inside the request so the two calls actually interleave
    # across the await rather than running one after the other.
    async def _delete(timer_id: str) -> None:
        await asyncio.sleep(0)

    mock_amazon_devices_client.delete_timer.side_effect = _delete

    # Voice intents call the entity directly, bypassing the PARALLEL_UPDATES
    # service semaphore, so two cancels of the same timer can overlap.
    await asyncio.gather(
        entity.async_cancel_timer(TEST_TIMER_RUNNING_ID),
        entity.async_cancel_timer(TEST_TIMER_RUNNING_ID),
    )

    # The lock serialized them: the timer is deleted once, the second is a no-op
    mock_amazon_devices_client.delete_timer.assert_awaited_once_with(
        TEST_TIMER_RUNNING_ID
    )

    # Dropping it from a push then reports it cancelled, leaving none active
    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]
    without_running = deepcopy(TEST_TIMERS)
    without_running[TEST_DEVICE_1_SN] = [without_running[TEST_DEVICE_1_SN][1]]
    await event_handler(without_running)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"


async def test_timer_add_time_to_paused_reports_unpaused_only(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test adding time to a paused timer reports only unpaused.

    Amazon re-arms (resumes) the paused timer to apply the change, so the push
    is indistinguishable from a plain resume and the amount cannot be derived
    across the pause; no time change is emitted for it.
    """
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.ADD_TIME,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ATTR_TIMER_ID: TEST_TIMER_PAUSED_ID,
            ATTR_DURATION: {"seconds": 30},
        },
        blocking=True,
    )
    mock_amazon_devices_client.change_timer.assert_awaited_once_with(
        TEST_TIMER_PAUSED_ID, timedelta(seconds=30)
    )

    # Amazon re-arms the timer and pushes it back running
    resumed = deepcopy(TEST_TIMERS)
    paused = resumed[TEST_DEVICE_1_SN][1]
    paused.status = TIMER_STATUS_RUNNING
    paused.finishes_at = datetime(2023, 10, 1, 7, 7, 30, tzinfo=UTC)
    paused.remaining_duration = None
    await event_handler(resumed)

    unpaused = await ws_client.receive_json()
    assert unpaused["event"]["event_type"] == "unpaused"
    assert unpaused["event"]["timer"]["timer_id"] == TEST_TIMER_PAUSED_ID

    # Re-pausing the timer is the next event seen, proving no time change was
    # emitted for the re-arm above.
    await event_handler(deepcopy(TEST_TIMERS))
    repaused = await ws_client.receive_json()
    assert repaused["event"]["event_type"] == "paused"
    assert repaused["event"]["timer"]["timer_id"] == TEST_TIMER_PAUSED_ID


async def test_timer_cancel_survives_unrelated_update(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an unrelated push between a cancel and its removal does not disrupt it."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.CANCEL_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID},
        blocking=True,
    )

    # An unrelated push (here DND) refreshes listeners while the coordinator's
    # timer cache still lists the just-cancelled timer; it must not emit a timer
    # event or lose the pending cancel.
    dnd_handler = mock_amazon_devices_client.on_dnd_event.append.call_args.args[0]
    await dnd_handler({TEST_DEVICE_1_SN: True})
    await hass.async_block_till_done()

    # The deletion then lands on a timer push and is reported as cancelled
    without_running = deepcopy(TEST_TIMERS)
    without_running[TEST_DEVICE_1_SN] = [without_running[TEST_DEVICE_1_SN][1]]
    await event_handler(without_running)

    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "cancelled"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID

    timers = await _get_timers(hass)
    assert all(timer["timer_id"] != TEST_TIMER_RUNNING_ID for timer in timers)
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"


async def test_timer_cancel_wins_removal_race(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a removal push landing mid-cancel still reports the timer as cancelled."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # The confirmation push drops the timer while delete_timer is still awaiting
    without_running = deepcopy(TEST_TIMERS)
    without_running[TEST_DEVICE_1_SN] = [without_running[TEST_DEVICE_1_SN][1]]

    async def _remove_mid_request(timer_id: str) -> None:
        await event_handler(deepcopy(without_running))

    mock_amazon_devices_client.delete_timer.side_effect = _remove_mid_request

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.CANCEL_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID},
        blocking=True,
    )

    # The id is already in _cancelling when the push drops it, so the removal
    # reports cancelled rather than a stray removed event.
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "cancelled"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID
    assert msg["event"]["timer"]["ended_at"] is not None

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"


async def _get_timers(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the entity's timers via the get_timers service."""
    result = await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.GET_TIMERS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    return result[ENTITY_ID]["timers"]


async def test_timer_total_duration_tracks_extension(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the progress total grows when a timer is extended past its duration."""
    await setup_integration(hass, mock_config_entry)

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # Extend the 10 minute timer so it now finishes 20 minutes from now
    timers = deepcopy(TEST_TIMERS)
    timers[TEST_DEVICE_1_SN][0].finishes_at = timers[TEST_DEVICE_1_SN][
        0
    ].finishes_at.replace(minute=25)
    await event_handler(timers)

    running = next(
        timer
        for timer in await _get_timers(hass)
        if timer["timer_id"] == TEST_TIMER_RUNNING_ID
    )
    assert running["remaining"] == 1200
    # Original duration was only 600 seconds; the total must cover the extension
    assert running["total_duration"] == 1200


async def test_timer_rename_updates_cache(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a push that only renames a timer is reflected in the cached items."""
    await setup_integration(hass, mock_config_entry)

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    timers = deepcopy(TEST_TIMERS)
    timers[TEST_DEVICE_1_SN][0].label = "Risotto"
    await event_handler(timers)

    running = next(
        timer
        for timer in await _get_timers(hass)
        if timer["timer_id"] == TEST_TIMER_RUNNING_ID
    )
    assert running["name"] == "Risotto"


async def test_timer_time_delta_past_deadline(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test extending a timer whose deadline already passed reports the full delta."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # The old deadline (07:10) has just elapsed, but the extend to 07:20 arrives
    # before any push reports the timer as still running past it.
    freezer.move_to("2023-10-01 07:11:00+00:00")
    timers = deepcopy(TEST_TIMERS)
    timers[TEST_DEVICE_1_SN][0].finishes_at = timers[TEST_DEVICE_1_SN][
        0
    ].finishes_at.replace(minute=20)
    await event_handler(timers)

    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "time_changed"
    # Full 10 minutes, not clamped by the elapsed deadline
    assert msg["event"]["delta"] == 600.0


async def test_timer_subtract_time_running_reports_clamped_delta(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test subtracting more than remaining reports the clamped delta observed.

    Amazon floors the new deadline just ahead of now rather than finishing the
    timer, and the time change reports that clamped amount read from the two
    deadlines, not the larger amount requested.
    """
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.SUBTRACT_TIME,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID,
            ATTR_DURATION: {"seconds": 600},
        },
        blocking=True,
    )
    mock_amazon_devices_client.change_timer.assert_awaited_once_with(
        TEST_TIMER_RUNNING_ID, timedelta(seconds=-600)
    )

    # 300s remained at 07:05; a 600s subtraction is floored to a deadline 1s out
    clamped = deepcopy(TEST_TIMERS)
    clamped[TEST_DEVICE_1_SN][0].finishes_at = datetime(
        2023, 10, 1, 7, 5, 1, tzinfo=UTC
    )
    await event_handler(clamped)

    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "time_changed"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID
    # 07:05:01 - 07:10:00, the clamped change, not the 600s requested
    assert msg["event"]["delta"] == -299.0


async def test_timer_finished_when_deadline_passes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a timer still pushed as running past its deadline is reported finished."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    assert (await ws_client.receive_json())["success"]
    assert (await ws_client.receive_json())["event"]["type"] == "timers"

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # Amazon keeps pushing a fired timer as running while it rings; the elapsed
    # deadline is how the finish is observed.
    freezer.move_to("2023-10-01 07:11:00+00:00")
    await event_handler(deepcopy(TEST_TIMERS))

    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "finished"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID
    assert msg["event"]["timer"]["ended_at"] is not None

    # A ringing timer no longer counts as active
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"

    # A later push that still lists it ringing does not re-emit finished; the
    # dismissal (it disappears) is surfaced as removed.
    await event_handler(deepcopy(TEST_TIMERS))
    dismissed = deepcopy(TEST_TIMERS)
    dismissed[TEST_DEVICE_1_SN] = [dismissed[TEST_DEVICE_1_SN][1]]
    await event_handler(dismissed)

    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "removed"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID


async def test_timer_finished_at_startup(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a timer already ringing when the entity is created is reported finished."""
    # The running timer's 07:10 deadline is already in the past at setup.
    freezer.move_to("2023-10-01 07:11:00+00:00")
    await setup_integration(hass, mock_config_entry)

    # A ringing timer is not counted as active
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"

    running = next(
        timer
        for timer in await _get_timers(hass)
        if timer["timer_id"] == TEST_TIMER_RUNNING_ID
    )
    assert running["status"] == "finished"
    assert running["ended_at"] is not None


async def test_timer_add_time_noop_when_finished(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adjusting time on a ringing (finished) timer does nothing."""
    await setup_integration(hass, mock_config_entry)

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # The running timer fires: still pushed as running past its deadline
    freezer.move_to("2023-10-01 07:11:00+00:00")
    await event_handler(deepcopy(TEST_TIMERS))

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        TimerListService.ADD_TIME,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ATTR_TIMER_ID: TEST_TIMER_RUNNING_ID,
            ATTR_DURATION: {"seconds": 30},
        },
        blocking=True,
    )

    mock_amazon_devices_client.change_timer.assert_not_awaited()


async def test_timer_finished_re_emits_after_rearm(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a re-armed timer finishing again emits a second finished event."""
    await setup_integration(hass, mock_config_entry)

    entity = async_get_timer_list_entity(hass, ENTITY_ID)
    assert entity is not None
    events: list[TimerListEventType] = []
    entity.async_subscribe_updates(lambda event: events.append(event.event_type))

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # The running timer fires past its deadline
    freezer.move_to("2023-10-01 07:11:00+00:00")
    await event_handler(deepcopy(TEST_TIMERS))

    # The same id is re-armed with a new future deadline, so it is active again
    freezer.move_to("2023-10-01 07:12:00+00:00")
    rearmed = deepcopy(TEST_TIMERS)
    rearmed[TEST_DEVICE_1_SN][0].finishes_at = datetime(2023, 10, 1, 7, 15, tzinfo=UTC)
    await event_handler(deepcopy(rearmed))

    # Its new deadline passes: finished must fire again, not stay suppressed by
    # the marker left over from the first finish.
    freezer.move_to("2023-10-01 07:16:00+00:00")
    await event_handler(deepcopy(rearmed))

    assert events.count(TimerListEventType.FINISHED) == 2
