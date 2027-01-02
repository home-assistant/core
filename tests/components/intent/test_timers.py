"""Tests for intent timers."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import conversation
from homeassistant.components.intent import DOMAIN
from homeassistant.components.intent.timers import (
    TIMER_DATA,
    MultipleTimersMatchedError,
    NoTimerCommandError,
    TimerEventType,
    TimerInfo,
    TimerManager,
    TimerNotFoundError,
    TimersNotSupportedError,
    _round_time,
    async_device_supports_timers,
    async_register_timer_handler,
)
from homeassistant.components.timer_list import DOMAIN as TIMER_LIST_DOMAIN
from homeassistant.const import ATTR_DEVICE_ID, ATTR_NAME
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    floor_registry as fr,
    intent,
)
from homeassistant.setup import async_setup_component

DELAYED_COMMAND = "turn on the lights"
DELAYED_COMMAND_ERROR = "Sorry, I am not aware of any device called lights"


@pytest.fixture
async def init_components(hass: HomeAssistant) -> None:
    """Initialize required components for tests."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, TIMER_LIST_DOMAIN, {})
    assert await async_setup_component(hass, "conversation", {})
    assert await async_setup_component(hass, DOMAIN, {})


async def test_start_finish_timer(hass: HomeAssistant, init_components) -> None:
    """Test starting a timer and having it finish."""
    device_id = "test_device"
    timer_name = "test timer"
    started_event = asyncio.Event()
    finished_event = asyncio.Event()

    timer_id: str | None = None

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal timer_id

        assert timer.name == timer_name
        assert timer.device_id == device_id
        assert timer.start_hours is None
        assert timer.start_minutes is None
        assert timer.start_seconds == 0
        assert timer.seconds_left == 0
        assert timer.created_seconds == 0

        if event_type == TimerEventType.STARTED:
            timer_id = timer.id
            started_event.set()
        elif event_type == TimerEventType.FINISHED:
            assert timer.id == timer_id
            finished_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    # A device that has been registered to handle timers is required
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "name": {"value": timer_name},
            "seconds": {"value": 0},
        },
        device_id=device_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await asyncio.gather(started_event.wait(), finished_event.wait())


async def test_cancel_timer(hass: HomeAssistant, init_components) -> None:
    """Test cancelling a timer."""
    device_id = "test_device"
    timer_name: str | None = None
    started_event = asyncio.Event()
    cancelled_event = asyncio.Event()

    timer_id: str | None = None

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal timer_id

        assert timer.device_id == device_id
        assert timer.start_hours == 1
        assert timer.start_minutes == 2
        assert timer.start_seconds == 3

        if timer_name is not None:
            assert timer.name == timer_name

        if event_type == TimerEventType.STARTED:
            timer_id = timer.id
            assert (
                timer.seconds_left
                == (60 * 60 * timer.start_hours)
                + (60 * timer.start_minutes)
                + timer.start_seconds
            )
            started_event.set()
        elif event_type == TimerEventType.CANCELLED:
            assert timer.id == timer_id
            assert timer.seconds_left == 0
            cancelled_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    # Cancel by starting time
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "hours": {"value": 1},
            "minutes": {"value": 2},
            "seconds": {"value": 3},
        },
        device_id=device_id,
    )

    async with asyncio.timeout(1):
        await started_event.wait()

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_TIMER,
        {
            "start_hours": {"value": 1},
            "start_minutes": {"value": 2},
            "start_seconds": {"value": 3},
        },
        device_id=device_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    # Cancel by name
    timer_name = "test timer"
    started_event.clear()
    cancelled_event.clear()

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "name": {"value": timer_name},
            "hours": {"value": 1},
            "minutes": {"value": 2},
            "seconds": {"value": 3},
        },
        device_id=device_id,
    )

    async with asyncio.timeout(1):
        await started_event.wait()

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_TIMER,
        {"name": {"value": timer_name}},
        device_id=device_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    # Cancel without a device
    timer_name = None
    started_event.clear()
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "hours": {"value": 1},
            "minutes": {"value": 2},
            "seconds": {"value": 3},
        },
        device_id=device_id,
    )

    async with asyncio.timeout(1):
        await started_event.wait()

    result = await intent.async_handle(hass, "test", intent.INTENT_CANCEL_TIMER, {})
    assert result.response_type is intent.IntentResponseType.ACTION_DONE


async def test_start_timer_child_device_inherits_area(
    hass: HomeAssistant,
    init_components,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test a timer on a child device inherits the parent device's area/floor."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    floor = floor_registry.async_create("first floor")
    area = area_registry.async_create("kitchen")
    area = area_registry.async_update(area.id, floor_id=floor.floor_id)

    parent = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("test", "parent")},
    )
    device_registry.async_update_device(parent.id, area_id=area.id)
    child = device_registry.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={("test", "child")},
        parent_device_id=parent.id,
    )

    started_event = asyncio.Event()
    started_timer: TimerInfo | None = None

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal started_timer
        if event_type == TimerEventType.STARTED:
            started_timer = timer
            started_event.set()

    async_register_timer_handler(hass, child.id, handle_timer)

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 5}},
        device_id=child.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    assert started_timer is not None
    # The child device has no area of its own, so it inherits the parent's.
    assert started_timer.area_id == area.id
    assert started_timer.area_name == "kitchen"
    assert started_timer.floor_id == floor.floor_id


async def test_increase_timer(hass: HomeAssistant, init_components) -> None:
    """Test increasing the time of a running timer."""
    device_id = "test_device"
    started_event = asyncio.Event()
    updated_event = asyncio.Event()
    cancelled_event = asyncio.Event()

    timer_name = "test timer"
    timer_id: str | None = None
    original_total_seconds = -1
    seconds_added = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal timer_id, original_total_seconds

        assert timer.device_id == device_id
        assert timer.start_hours == 1
        assert timer.start_minutes == 2
        assert timer.start_seconds == 3

        if timer_name is not None:
            assert timer.name == timer_name

        if event_type == TimerEventType.STARTED:
            timer_id = timer.id
            original_total_seconds = (
                (60 * 60 * timer.start_hours)
                + (60 * timer.start_minutes)
                + timer.start_seconds
            )
            assert timer.created_seconds == original_total_seconds
            started_event.set()
        elif event_type == TimerEventType.UPDATED:
            assert timer.id == timer_id

            # Timer was increased
            assert timer.seconds_left > original_total_seconds
            assert timer.created_seconds == original_total_seconds + seconds_added
            updated_event.set()
        elif event_type == TimerEventType.CANCELLED:
            assert timer.id == timer_id
            cancelled_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "name": {"value": timer_name},
            "hours": {"value": 1},
            "minutes": {"value": 2},
            "seconds": {"value": 3},
        },
        device_id=device_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    # Adding 0 seconds has no effect
    seconds_added = 0
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_INCREASE_TIMER,
        {
            "start_hours": {"value": 1},
            "start_minutes": {"value": 2},
            "start_seconds": {"value": 3},
            "hours": {"value": 0},
            "minutes": {"value": 0},
            "seconds": {"value": 0},
        },
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    assert not updated_event.is_set()

    # Add 30 seconds to the timer
    seconds_added = (1 * 60 * 60) + (5 * 60) + 30
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_INCREASE_TIMER,
        {
            "start_hours": {"value": 1},
            "start_minutes": {"value": 2},
            "start_seconds": {"value": 3},
            "hours": {"value": 1},
            "minutes": {"value": 5},
            "seconds": {"value": 30},
        },
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()

    # Cancel the timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_TIMER,
        {"name": {"value": timer_name}},
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()


async def test_decrease_timer(hass: HomeAssistant, init_components) -> None:
    """Test decreasing the time of a running timer."""
    device_id = "test_device"
    started_event = asyncio.Event()
    updated_event = asyncio.Event()
    cancelled_event = asyncio.Event()

    timer_name = "test timer"
    timer_id: str | None = None
    original_total_seconds = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal timer_id, original_total_seconds

        assert timer.device_id == device_id
        assert timer.start_hours == 1
        assert timer.start_minutes == 2
        assert timer.start_seconds == 3

        if timer_name is not None:
            assert timer.name == timer_name

        if event_type == TimerEventType.STARTED:
            timer_id = timer.id
            original_total_seconds = (
                (60 * 60 * timer.start_hours)
                + (60 * timer.start_minutes)
                + timer.start_seconds
            )
            started_event.set()
        elif event_type == TimerEventType.UPDATED:
            assert timer.id == timer_id

            # Timer was decreased
            assert timer.seconds_left <= (original_total_seconds - 30)
            assert timer.created_seconds == original_total_seconds

            updated_event.set()
        elif event_type == TimerEventType.CANCELLED:
            assert timer.id == timer_id
            cancelled_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "name": {"value": timer_name},
            "hours": {"value": 1},
            "minutes": {"value": 2},
            "seconds": {"value": 3},
        },
        device_id=device_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    # Remove 30 seconds from the timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_DECREASE_TIMER,
        {
            "start_hours": {"value": 1},
            "start_minutes": {"value": 2},
            "start_seconds": {"value": 3},
            "seconds": {"value": 30},
        },
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    # Cancel the timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_TIMER,
        {"name": {"value": timer_name}},
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()


async def test_decrease_timer_below_zero(hass: HomeAssistant, init_components) -> None:
    """Test decreasing the time of a running timer below 0 seconds."""
    started_event = asyncio.Event()
    updated_event = asyncio.Event()
    finished_event = asyncio.Event()

    device_id = "test_device"
    timer_id: str | None = None
    original_total_seconds = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal timer_id, original_total_seconds

        assert timer.device_id == device_id
        assert timer.name is None
        assert timer.start_hours == 1
        assert timer.start_minutes == 2
        assert timer.start_seconds == 3

        if event_type == TimerEventType.STARTED:
            timer_id = timer.id
            original_total_seconds = (
                (60 * 60 * timer.start_hours)
                + (60 * timer.start_minutes)
                + timer.start_seconds
            )
            started_event.set()
        elif event_type == TimerEventType.UPDATED:
            assert timer.id == timer_id

            # Timer was decreased below zero
            assert timer.seconds_left == 0

            updated_event.set()
        elif event_type == TimerEventType.FINISHED:
            assert timer.id == timer_id
            finished_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "hours": {"value": 1},
            "minutes": {"value": 2},
            "seconds": {"value": 3},
        },
        device_id=device_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    # Remove more time than was on the timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_DECREASE_TIMER,
        {
            "start_hours": {"value": 1},
            "start_minutes": {"value": 2},
            "start_seconds": {"value": 3},
            "seconds": {"value": original_total_seconds + 1},
        },
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await asyncio.gather(
            started_event.wait(), updated_event.wait(), finished_event.wait()
        )


async def test_find_timer_failed(hass: HomeAssistant, init_components) -> None:
    """Test finding a timer with the wrong info."""
    device_id = "test_device"

    # No device id
    with pytest.raises(TimersNotSupportedError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_START_TIMER,
            {"minutes": {"value": 5}},
            device_id=None,
        )

    # Unregistered device
    with pytest.raises(TimersNotSupportedError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_START_TIMER,
            {"minutes": {"value": 5}},
            device_id=device_id,
        )

    # Must register a handler before we can do anything with timers
    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        pass

    async_register_timer_handler(hass, device_id, handle_timer)

    # Start a 5 minute timer for pizza
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "pizza"}, "minutes": {"value": 5}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Right name
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_INCREASE_TIMER,
        {"name": {"value": "PIZZA "}, "minutes": {"value": 1}},
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Wrong name
    with pytest.raises(intent.IntentError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_CANCEL_TIMER,
            {"name": {"value": "does-not-exist"}},
        )

    # Right start time
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_INCREASE_TIMER,
        {"start_minutes": {"value": 5}, "minutes": {"value": 1}},
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Wrong start time
    with pytest.raises(intent.IntentError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_CANCEL_TIMER,
            {"start_minutes": {"value": 1}},
        )


async def test_disambiguation(
    hass: HomeAssistant,
    init_components,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test finding a timer by disambiguating with area/floor."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    cancelled_event = asyncio.Event()
    timer_info: TimerInfo | None = None

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal timer_info

        if event_type == TimerEventType.CANCELLED:
            timer_info = timer
            cancelled_event.set()

    # Alice is upstairs in the study
    floor_upstairs = floor_registry.async_create("upstairs")
    area_study = area_registry.async_create("study")
    area_study = area_registry.async_update(
        area_study.id, floor_id=floor_upstairs.floor_id
    )
    device_alice_study = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "alice")},
    )
    device_registry.async_update_device(device_alice_study.id, area_id=area_study.id)

    # Bob is downstairs in the kitchen
    floor_downstairs = floor_registry.async_create("downstairs")
    area_kitchen = area_registry.async_create("kitchen")
    area_kitchen = area_registry.async_update(
        area_kitchen.id, floor_id=floor_downstairs.floor_id
    )
    device_bob_kitchen_1 = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "bob")},
    )
    device_registry.async_update_device(
        device_bob_kitchen_1.id, area_id=area_kitchen.id
    )

    async_register_timer_handler(hass, device_alice_study.id, handle_timer)
    async_register_timer_handler(hass, device_bob_kitchen_1.id, handle_timer)

    # Alice: set a 3 minute timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 3}},
        device_id=device_alice_study.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Bob: set a 3 minute timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 3}},
        device_id=device_bob_kitchen_1.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Alice should hear her timer listed first
    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=device_alice_study.id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 2
    assert timers[0].get(ATTR_DEVICE_ID) == device_alice_study.id
    assert timers[1].get(ATTR_DEVICE_ID) == device_bob_kitchen_1.id

    # Bob should hear his timer listed first
    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=device_bob_kitchen_1.id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 2
    assert timers[0].get(ATTR_DEVICE_ID) == device_bob_kitchen_1.id
    assert timers[1].get(ATTR_DEVICE_ID) == device_alice_study.id

    # Alice: cancel my timer
    cancelled_event.clear()
    timer_info = None
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_TIMER, {}, device_id=device_alice_study.id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    # Verify this is the 3 minute timer from Alice
    assert timer_info is not None
    assert timer_info.device_id == device_alice_study.id
    assert timer_info.start_minutes == 3

    # Cancel Bob's timer
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_TIMER, {}, device_id=device_bob_kitchen_1.id
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    # Add two new devices in two new areas, one upstairs and one downstairs
    area_bedroom = area_registry.async_create("bedroom")
    area_bedroom = area_registry.async_update(
        area_bedroom.id, floor_id=floor_upstairs.floor_id
    )
    device_alice_bedroom = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "alice-2")},
    )
    device_registry.async_update_device(
        device_alice_bedroom.id, area_id=area_bedroom.id
    )

    area_living_room = area_registry.async_create("living_room")
    area_living_room = area_registry.async_update(
        area_living_room.id, floor_id=floor_downstairs.floor_id
    )
    device_bob_living_room = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "bob-2")},
    )
    device_registry.async_update_device(
        device_bob_living_room.id, area_id=area_living_room.id
    )

    async_register_timer_handler(hass, device_alice_bedroom.id, handle_timer)
    async_register_timer_handler(hass, device_bob_living_room.id, handle_timer)

    # Alice: set a 3 minute timer (study)
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 3}},
        device_id=device_alice_study.id,
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    # Alice: set a 3 minute timer (bedroom)
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 3}},
        device_id=device_alice_bedroom.id,
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    # Bob: set a 3 minute timer (kitchen)
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 3}},
        device_id=device_bob_kitchen_1.id,
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    # Bob: set a 3 minute timer (living room)
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 3}},
        device_id=device_bob_living_room.id,
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    # Alice should hear the timer in her area first, then on her floor, then
    # elsewhere.
    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=device_alice_study.id
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 4
    assert timers[0].get(ATTR_DEVICE_ID) == device_alice_study.id
    assert timers[1].get(ATTR_DEVICE_ID) == device_alice_bedroom.id
    assert timers[2].get(ATTR_DEVICE_ID) == device_bob_kitchen_1.id
    assert timers[3].get(ATTR_DEVICE_ID) == device_bob_living_room.id

    # Alice cancels the study timer from study
    cancelled_event.clear()
    timer_info = None
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_TIMER, {}, device_id=device_alice_study.id
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    # Verify this is the 3 minute timer from Alice in the study
    assert timer_info is not None
    assert timer_info.device_id == device_alice_study.id
    assert timer_info.start_minutes == 3

    # Trying to cancel the remaining two timers from a disconnected area fails
    area_garage = area_registry.async_create("garage")
    device_garage = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "garage")},
    )
    device_registry.async_update_device(device_garage.id, area_id=area_garage.id)
    async_register_timer_handler(hass, device_garage.id, handle_timer)

    with pytest.raises(MultipleTimersMatchedError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_CANCEL_TIMER,
            {},
            device_id=device_garage.id,
        )

    # Alice cancels the bedroom timer from study (same floor)
    cancelled_event.clear()
    timer_info = None
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_TIMER, {}, device_id=device_alice_study.id
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    # Verify this is the 3 minute timer from Alice in the bedroom
    assert timer_info is not None
    assert timer_info.device_id == device_alice_bedroom.id
    assert timer_info.start_minutes == 3

    # Add a second device in the kitchen
    device_bob_kitchen_2 = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "bob-3")},
    )
    device_registry.async_update_device(
        device_bob_kitchen_2.id, area_id=area_kitchen.id
    )

    async_register_timer_handler(hass, device_bob_kitchen_2.id, handle_timer)

    # Bob cancels the kitchen timer from a different device
    cancelled_event.clear()
    timer_info = None
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_TIMER, {}, device_id=device_bob_kitchen_2.id
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    assert timer_info is not None
    assert timer_info.device_id == device_bob_kitchen_1.id
    assert timer_info.start_minutes == 3

    # Bob cancels the living room timer from the kitchen
    cancelled_event.clear()
    timer_info = None
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_TIMER, {}, device_id=device_bob_kitchen_2.id
    )
    assert result.response_type == intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await cancelled_event.wait()

    assert timer_info is not None
    assert timer_info.device_id == device_bob_living_room.id
    assert timer_info.start_minutes == 3


@pytest.mark.usefixtures("init_components")
async def test_timer_without_floor(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Missing floors must not break a tie after a timer's area is deleted."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    def speaker(area: ar.AreaEntry) -> str:
        device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("test", area.id)}
        )
        device_registry.async_update_device(device.id, area_id=area.id)
        async_register_timer_handler(hass, device.id, MagicMock())
        return device.id

    downstairs = floor_registry.async_create("Downstairs")
    upstairs = floor_registry.async_create("Upstairs")
    kitchen = area_registry.async_create("Kitchen", floor_id=downstairs.floor_id)
    bedroom = area_registry.async_create("Bedroom", floor_id=upstairs.floor_id)
    caller = speaker(area_registry.async_create("Garage"))
    kitchen_id = speaker(kitchen)
    bedroom_id = speaker(bedroom)
    manager = hass.data[TIMER_DATA]
    first = manager.start_timer(kitchen_id, None, 5, None, "en", name="tea")
    second = manager.start_timer(bedroom_id, None, 5, None, "en", name="tea")
    area_registry.async_delete(bedroom.id)

    with pytest.raises(MultipleTimersMatchedError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_CANCEL_TIMER,
            {"name": {"value": "tea"}},
            device_id=caller,
        )
    assert set(manager.timers) == {first, second}

    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=caller
    )
    assert [timer[ATTR_DEVICE_ID] for timer in result.speech_slots["timers"]] == [
        kitchen_id,
        bedroom_id,
    ]


async def test_pause_unpause_timer(hass: HomeAssistant, init_components) -> None:
    """Test pausing and unpausing a running timer."""
    device_id = "test_device"

    started_event = asyncio.Event()
    updated_event = asyncio.Event()

    expected_active = True

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        if event_type == TimerEventType.STARTED:
            started_event.set()
        elif event_type == TimerEventType.UPDATED:
            assert timer.is_active == expected_active
            updated_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 5}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    # Pause the timer
    expected_active = False
    result = await intent.async_handle(hass, "test", intent.INTENT_PAUSE_TIMER, {})
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()

    # Pausing again will fail because there are no running timers
    with pytest.raises(TimerNotFoundError):
        await intent.async_handle(hass, "test", intent.INTENT_PAUSE_TIMER, {})

    # Unpause the timer
    updated_event.clear()
    expected_active = True
    result = await intent.async_handle(hass, "test", intent.INTENT_UNPAUSE_TIMER, {})
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()

    # Unpausing again will fail because there are no paused timers
    with pytest.raises(TimerNotFoundError):
        await intent.async_handle(hass, "test", intent.INTENT_UNPAUSE_TIMER, {})


async def test_timer_not_found(hass: HomeAssistant) -> None:
    """Test invalid timer ids raise TimerNotFoundError."""
    timer_manager = TimerManager(hass)

    with pytest.raises(TimerNotFoundError):
        await timer_manager.async_cancel_timer("does-not-exist")

    with pytest.raises(TimerNotFoundError):
        await timer_manager.async_add_time("does-not-exist", timedelta(seconds=1))

    with pytest.raises(TimerNotFoundError):
        await timer_manager.async_add_time("does-not-exist", timedelta(seconds=-1))

    with pytest.raises(TimerNotFoundError):
        await timer_manager.async_pause_timer("does-not-exist")

    with pytest.raises(TimerNotFoundError):
        await timer_manager.async_unpause_timer("does-not-exist")


async def test_timer_manager_pause_unpause(hass: HomeAssistant) -> None:
    """Test that pausing/unpausing again will not have an affect."""
    timer_manager = TimerManager(hass)

    # Start a timer
    handle_timer = MagicMock()

    device_id = "test_device"
    timer_manager.register_handler(device_id, handle_timer)

    timer_id = timer_manager.start_timer(
        device_id,
        hours=None,
        minutes=5,
        seconds=None,
        language=hass.config.language,
    )

    assert timer_id in timer_manager.timers
    assert timer_manager.timers[timer_id].is_active

    # Pause
    handle_timer.reset_mock()
    await timer_manager.async_pause_timer(timer_id)
    handle_timer.assert_called_once()

    # Pausing again does not call handler
    handle_timer.reset_mock()
    await timer_manager.async_pause_timer(timer_id)
    handle_timer.assert_not_called()

    # Unpause
    handle_timer.reset_mock()
    await timer_manager.async_unpause_timer(timer_id)
    handle_timer.assert_called_once()

    # Unpausing again does not call handler
    handle_timer.reset_mock()
    await timer_manager.async_unpause_timer(timer_id)
    handle_timer.assert_not_called()


async def test_timers_not_supported(hass: HomeAssistant) -> None:
    """Test unregistered device ids raise TimersNotSupportedError."""
    timer_manager = TimerManager(hass)

    with pytest.raises(TimersNotSupportedError):
        timer_manager.start_timer(
            "does-not-exist",
            hours=None,
            minutes=5,
            seconds=None,
            language=hass.config.language,
        )

    # Start a timer
    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        pass

    device_id = "test_device"
    unregister = timer_manager.register_handler(device_id, handle_timer)

    timer_id = timer_manager.start_timer(
        device_id,
        hours=None,
        minutes=5,
        seconds=None,
        language=hass.config.language,
    )

    # Unregister handler so device no longer "supports" timers
    unregister()

    # All operations on the timer should not crash
    await timer_manager.async_add_time(timer_id, timedelta(seconds=1))

    await timer_manager.async_add_time(timer_id, timedelta(seconds=-1))

    await timer_manager.async_pause_timer(timer_id)

    await timer_manager.async_unpause_timer(timer_id)

    await timer_manager.async_cancel_timer(timer_id)


async def test_timer_status_with_names(hass: HomeAssistant, init_components) -> None:
    """Test getting the status of named timers."""
    device_id = "test_device"

    started_event = asyncio.Event()
    num_started = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal num_started

        if event_type == TimerEventType.STARTED:
            num_started += 1
            if num_started == 4:
                started_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    # Start timers with names
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "pizza"}, "minutes": {"value": 10}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "pizza"}, "minutes": {"value": 15}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "cookies"}, "minutes": {"value": 20}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "chicken"}, "hours": {"value": 2}, "seconds": {"value": 30}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Wait for all timers to start
    async with asyncio.timeout(1):
        await started_event.wait()

    # No constraints returns all timers
    for handle_device_id in (device_id, None):
        result = await intent.async_handle(
            hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=handle_device_id
        )
        assert result.response_type is intent.IntentResponseType.ACTION_DONE
        timers = result.speech_slots.get("timers", [])
        assert len(timers) == 4
        assert {t.get(ATTR_NAME) for t in timers} == {"pizza", "cookies", "chicken"}

    # Get status of cookie timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"name": {"value": "cookies"}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 1
    assert timers[0].get(ATTR_NAME) == "cookies"
    assert timers[0].get("start_minutes") == 20

    # Get status of pizza timers
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"name": {"value": "pizza"}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 2
    assert timers[0].get(ATTR_NAME) == "pizza"
    assert timers[1].get(ATTR_NAME) == "pizza"
    assert {timers[0].get("start_minutes"), timers[1].get("start_minutes")} == {10, 15}

    # Get status of one pizza timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"name": {"value": "pizza"}, "start_minutes": {"value": 10}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 1
    assert timers[0].get(ATTR_NAME) == "pizza"
    assert timers[0].get("start_minutes") == 10

    # Get status of one chicken timer
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {
            "name": {"value": "chicken"},
            "start_hours": {"value": 2},
            "start_seconds": {"value": 30},
        },
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 1
    assert timers[0].get(ATTR_NAME) == "chicken"
    assert timers[0].get("start_hours") == 2
    assert timers[0].get("start_minutes") == 0
    assert timers[0].get("start_seconds") == 30

    # Wrong name results in an empty list
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"name": {"value": "does-not-exist"}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 0

    # Wrong start time results in an empty list
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {
            "start_hours": {"value": 100},
            "start_minutes": {"value": 100},
            "start_seconds": {"value": 100},
        },
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 0


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("area_name", "living_room"),
    [
        pytest.param("living room", "living room", id="name"),
        pytest.param("living room", "lounge", id="alias"),
        pytest.param("living room", "sitting room", id="trimmed-alias"),
        pytest.param("living room\u00a0", "living room\u00a0", id="nonbreaking-space"),
        pytest.param("living room\u00a0", "living room", id="trimmed-registered-name"),
        pytest.param("living room", "\tliving room\t", id="trimmed-name"),
    ],
)
async def test_area_filter(
    hass: HomeAssistant,
    area_name: str,
    living_room: str,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test targeting timers by area name or alias."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    area_kitchen = area_registry.async_create("kitchen")
    device_kitchen = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "kitchen-device")},
    )
    device_registry.async_update_device(device_kitchen.id, area_id=area_kitchen.id)

    area_living_room = area_registry.async_create(
        area_name, aliases={"Lounge", "\tSitting room\u00a0", "Sitting room\t"}
    )
    device_living_room = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "living_room-device")},
    )
    device_registry.async_update_device(
        device_living_room.id, area_id=area_living_room.id
    )

    started_event = asyncio.Event()
    num_timers = 3
    num_started = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal num_started

        if event_type == TimerEventType.STARTED:
            num_started += 1
            if num_started == num_timers:
                started_event.set()

    async_register_timer_handler(hass, device_kitchen.id, handle_timer)
    async_register_timer_handler(hass, device_living_room.id, handle_timer)

    # Start timers in different areas
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "pizza"}, "minutes": {"value": 10}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "tv"}, "minutes": {"value": 10}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "media"}, "minutes": {"value": 15}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Wait for all timers to start
    async with asyncio.timeout(1):
        await started_event.wait()

    # No constraints returns all timers
    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=device_kitchen.id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == num_timers
    assert {t.get(ATTR_NAME) for t in timers} == {"pizza", "tv", "media"}

    # Filter by area (target kitchen from living room)
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": "kitchen"}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 1
    assert timers[0].get(ATTR_NAME) == "pizza"

    # Filter by area (target living room from kitchen)
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": living_room}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 2
    assert {t.get(ATTR_NAME) for t in timers} == {"tv", "media"}

    # Filter by area + name
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": living_room}, "name": {"value": "tv"}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 1
    assert timers[0].get(ATTR_NAME) == "tv"

    # Filter by area + time
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": living_room}, "start_minutes": {"value": 15}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 1
    assert timers[0].get(ATTR_NAME) == "media"

    # Filter by area that doesn't exist
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": "does-not-exist"}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 0

    # Cancel by area + time
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_TIMER,
        {"area": {"value": living_room}, "start_minutes": {"value": 15}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Cancel by area
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_TIMER,
        {"area": {"value": living_room}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Get status with device missing
    with patch(
        "homeassistant.helpers.device_registry.DeviceRegistry.async_get",
        return_value=None,
    ):
        result = await intent.async_handle(
            hass,
            "test",
            intent.INTENT_TIMER_STATUS,
            device_id=device_kitchen.id,
        )
        assert result.response_type is intent.IntentResponseType.ACTION_DONE
        timers = result.speech_slots.get("timers", [])
        assert len(timers) == 1

    # Get status with area missing
    with patch(
        "homeassistant.helpers.area_registry.AreaRegistry.async_get_area",
        return_value=None,
    ):
        result = await intent.async_handle(
            hass,
            "test",
            intent.INTENT_TIMER_STATUS,
            device_id=device_kitchen.id,
        )
        assert result.response_type is intent.IntentResponseType.ACTION_DONE
        timers = result.speech_slots.get("timers", [])
        assert len(timers) == 1


def test_round_time() -> None:
    """Test lower-precision time rounded."""

    # hours
    assert _round_time(1, 10, 30) == (1, 0, 0)
    assert _round_time(1, 48, 30) == (2, 0, 0)
    assert _round_time(2, 25, 30) == (2, 30, 0)

    # minutes
    assert _round_time(0, 1, 10) == (0, 1, 0)
    assert _round_time(0, 1, 48) == (0, 2, 0)
    assert _round_time(0, 2, 25) == (0, 2, 30)

    # seconds
    assert _round_time(0, 0, 6) == (0, 0, 6)
    assert _round_time(0, 0, 15) == (0, 0, 10)
    assert _round_time(0, 0, 58) == (0, 1, 0)
    assert _round_time(0, 0, 25) == (0, 0, 20)
    assert _round_time(0, 0, 35) == (0, 0, 30)


async def test_start_timer_with_conversation_command(
    hass: HomeAssistant, init_components
) -> None:
    """Test starting a timer with an conversation command and having it finish."""
    device_id = "test_device"
    timer_name = "test timer"
    test_command = "turn on the lights"
    agent_id = "test_agent"
    request_context = Context(user_id="test_user")

    mock_handle_timer = MagicMock()
    async_register_timer_handler(hass, device_id, mock_handle_timer)

    timer_manager = TimerManager(hass)
    with pytest.raises(ValueError):
        timer_manager.start_timer(
            device_id=None,
            hours=None,
            minutes=5,
            seconds=None,
            language=hass.config.language,
        )

    with patch("homeassistant.components.conversation.async_converse") as mock_converse:
        result = await intent.async_handle(
            hass,
            "test",
            intent.INTENT_START_TIMER,
            {
                "name": {"value": timer_name},
                "seconds": {"value": 0},
                "conversation_command": {"value": test_command},
            },
            context=request_context,
            device_id=device_id,
            conversation_agent_id=agent_id,
        )

        assert result.response_type is intent.IntentResponseType.ACTION_DONE

        # No timer events for delayed commands
        mock_handle_timer.assert_not_called()

        # Wait for process service call to finish
        await hass.async_block_till_done()
        mock_converse.assert_called_once()
        assert mock_converse.call_args.args[1] == test_command

        # The command runs as the user who set the timer, linked to the request.
        command_context = mock_converse.call_args.kwargs["context"]
        assert command_context.user_id == request_context.user_id
        assert command_context.parent_id == request_context.id


def _delayed_command_acted() -> intent.IntentResponse:
    """Return the response of a delayed command that acted."""
    return intent.IntentResponse(language="en")


def _delayed_command_failed() -> intent.IntentResponse:
    """Return the response of a delayed command that could not act."""
    response = intent.IntentResponse(language="en")
    response.async_set_error(
        intent.IntentResponseErrorCode.NO_VALID_TARGETS, DELAYED_COMMAND_ERROR
    )
    return response


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("make_response", "expected_warnings"),
    [
        pytest.param(_delayed_command_acted, [], id="command_acted"),
        pytest.param(
            _delayed_command_failed,
            [
                f"Delayed command failed: command={DELAYED_COMMAND},"
                f" code=no_valid_targets, response={DELAYED_COMMAND_ERROR}"
            ],
            id="command_failed",
        ),
    ],
)
async def test_start_timer_conversation_command_result_logged(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    make_response: Callable[[], intent.IntentResponse],
    expected_warnings: list[str],
) -> None:
    """Test that a delayed command which could not act is logged.

    Nothing listens to the response of a delayed command, so an error is
    otherwise invisible.
    """
    with patch(
        "homeassistant.components.conversation.async_converse",
        return_value=conversation.ConversationResult(response=make_response()),
    ):
        result = await intent.async_handle(
            hass,
            "test",
            intent.INTENT_START_TIMER,
            {
                "seconds": {"value": 0},
                "conversation_command": {"value": DELAYED_COMMAND},
            },
            device_id="test_device",
            conversation_agent_id="test_agent",
        )

        assert result.response_type is intent.IntentResponseType.ACTION_DONE

        # The delayed command runs in a background task
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == "homeassistant.components.intent.timers"
        and record.levelno == logging.WARNING
    ] == expected_warnings


async def test_start_timer_with_sentence_trigger_validation(
    hass: HomeAssistant, init_components
) -> None:
    """Test timer with conversation command validates sentence triggers."""
    device_id = "test_device"
    timer_name = "test timer"
    test_command = "turn on the lights"
    agent_id = None  # Default agent

    with patch(
        "homeassistant.components.conversation.async_get_agent"
    ) as mock_get_agent:
        mock_agent = MagicMock(spec=conversation.default_agent.DefaultAgent)
        mock_agent.async_recognize_sentence_trigger = AsyncMock(
            return_value=MagicMock(),
        )
        mock_agent.async_recognize_intents = AsyncMock(return_value=[])
        mock_get_agent.return_value = mock_agent

        result = await intent.async_handle(
            hass,
            "test",
            intent.INTENT_START_TIMER,
            {
                "name": {"value": timer_name},
                "seconds": {"value": 5},
                "conversation_command": {"value": test_command},
            },
            device_id=device_id,
            conversation_agent_id=agent_id,
        )

        assert result.response_type is intent.IntentResponseType.ACTION_DONE

        # Verify the sentence trigger was checked
        mock_agent.async_recognize_sentence_trigger.assert_called_once()

        # Verify timer was created successfully
        timer_manager = hass.data[TIMER_DATA]
        assert len(timer_manager.timers) == 1


async def test_start_timer_with_invalid_conversation_command(
    hass: HomeAssistant, init_components
) -> None:
    """Test starting a timer with an invalid conversation command fails validation."""
    device_id = "test_device"
    timer_name = "test timer"
    invalid_command = "invalid command that does not exist"
    agent_id = None  # Default agent

    with pytest.raises(NoTimerCommandError):
        await intent.async_handle(
            hass,
            "test",
            intent.INTENT_START_TIMER,
            {
                "name": {"value": timer_name},
                "seconds": {"value": 5},
                "conversation_command": {"value": invalid_command},
            },
            device_id=device_id,
            conversation_agent_id=agent_id,
        )

    # Verify no timer was created
    timer_manager = hass.data[TIMER_DATA]
    assert len(timer_manager.timers) == 0


async def test_start_timer_with_conversation_command_skip_validation(
    hass: HomeAssistant, init_components
) -> None:
    """Test timer with conversation command skips validation for non-default agents."""
    device_id = "test_device"
    timer_name = "test timer"
    invalid_command = "invalid command that does not exist"
    agent_id = "conversation.test_llm_agent"

    # This should NOT raise an error because validation is
    # skipped for all non-default agents
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {
            "name": {"value": timer_name},
            "seconds": {"value": 5},
            "conversation_command": {"value": invalid_command},
        },
        device_id=device_id,
        conversation_agent_id=agent_id,
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Verify timer was created successfully despite invalid command
    timer_manager = hass.data[TIMER_DATA]
    assert len(timer_manager.timers) == 1

    # A delayed command must not appear in the list of voice timers.
    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=device_id
    )
    assert result.speech_slots["timers"] == []


async def test_pause_unpause_timer_disambiguate(
    hass: HomeAssistant, init_components
) -> None:
    """Test disamgibuating timers by their paused state."""
    device_id = "test_device"
    started_timer_ids: list[str] = []
    paused_timer_ids: list[str] = []
    unpaused_timer_ids: list[str] = []

    started_event = asyncio.Event()
    updated_event = asyncio.Event()

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        if event_type == TimerEventType.STARTED:
            started_event.set()
            started_timer_ids.append(timer.id)
        elif event_type == TimerEventType.UPDATED:
            updated_event.set()
            if timer.is_active:
                unpaused_timer_ids.append(timer.id)
            else:
                paused_timer_ids.append(timer.id)

    async_register_timer_handler(hass, device_id, handle_timer)

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 5}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()

    # Pause the timer
    result = await intent.async_handle(
        hass, "test", intent.INTENT_PAUSE_TIMER, {}, device_id=device_id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()

    # Start another timer
    started_event.clear()
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"minutes": {"value": 10}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await started_event.wait()
        assert len(started_timer_ids) == 2

    # We can pause the more recent timer without more information because the
    # first one is paused.
    updated_event.clear()
    result = await intent.async_handle(
        hass, "test", intent.INTENT_PAUSE_TIMER, {}, device_id=device_id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()
        assert len(paused_timer_ids) == 2
        assert paused_timer_ids[1] == started_timer_ids[1]

    # We have to explicitly unpause now
    updated_event.clear()
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_UNPAUSE_TIMER,
        {"start_minutes": {"value": 10}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()
        assert len(unpaused_timer_ids) == 1
        assert unpaused_timer_ids[0] == started_timer_ids[1]

    # We can resume the older timer without more information because the
    # second one is running.
    updated_event.clear()
    result = await intent.async_handle(
        hass, "test", intent.INTENT_UNPAUSE_TIMER, {}, device_id=device_id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    async with asyncio.timeout(1):
        await updated_event.wait()
        assert len(unpaused_timer_ids) == 2
        assert unpaused_timer_ids[1] == started_timer_ids[0]


async def test_async_device_supports_timers(hass: HomeAssistant) -> None:
    """Test async_device_supports_timers function."""
    device_id = "test_device"

    # Before intent initialization
    assert not async_device_supports_timers(hass, device_id)

    # After intent initialization
    assert await async_setup_component(hass, TIMER_LIST_DOMAIN, {})
    assert await async_setup_component(hass, DOMAIN, {})
    assert not async_device_supports_timers(hass, device_id)

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        pass

    async_register_timer_handler(hass, device_id, handle_timer)

    # After handler registration
    assert async_device_supports_timers(hass, device_id)


async def test_cancel_all_timers(hass: HomeAssistant, init_components) -> None:
    """Test cancelling all timers."""
    device_id = "test_device"

    started_event = asyncio.Event()
    num_started = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal num_started

        if event_type == TimerEventType.STARTED:
            num_started += 1
            if num_started == 3:
                started_event.set()

    async_register_timer_handler(hass, device_id, handle_timer)

    # Start timers
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "pizza"}, "minutes": {"value": 10}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "tv"}, "minutes": {"value": 10}},
        device_id=device_id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result2 = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "media"}, "minutes": {"value": 15}},
        device_id=device_id,
    )
    assert result2.response_type is intent.IntentResponseType.ACTION_DONE

    # Wait for all timers to start
    async with asyncio.timeout(1):
        await started_event.wait()

    # Cancel all timers
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_ALL_TIMERS, {}, device_id=device_id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.speech_slots.get("canceled", 0) == 3

    # No timers should be running for test_device
    result = await intent.async_handle(
        hass, "test", intent.INTENT_TIMER_STATUS, {}, device_id=device_id
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 0


@pytest.mark.usefixtures("init_components")
async def test_cancel_timers_in_recreated_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Reusing an area ID must not target the previous occupant's timers."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    area = area_registry.async_create("Office")
    area_registry.async_update(area.id, name="Study")
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "speaker")}
    )
    device_registry.async_update_device(device.id, area_id=area.id)
    async_register_timer_handler(hass, device.id, MagicMock())
    manager = hass.data[TIMER_DATA]
    timer_id = manager.start_timer(device.id, None, 5, None, "en", name="tea")

    area_registry.async_delete(area.id)
    office = area_registry.async_create("Office")
    assert office.id == area.id

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": office.name}},
        device_id=device.id,
    )
    assert result.speech_slots["canceled"] == 0
    assert timer_id in manager.timers


@pytest.fixture
def start_area_timer(
    hass: HomeAssistant, init_components, device_registry: dr.DeviceRegistry
) -> Callable[[ar.AreaEntry], str]:
    """Start a timer on a new device in the given area."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    manager = hass.data[TIMER_DATA]

    def start_timer(area: ar.AreaEntry) -> str:
        device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("test", area.id)}
        )
        device_registry.async_update_device(device.id, area_id=area.id)
        async_register_timer_handler(hass, device.id, MagicMock())
        return manager.start_timer(device.id, None, 5, None, "en", name="tea")

    return start_timer


@pytest.mark.parametrize(
    ("name", "other_name", "area_slot"),
    [
        pytest.param("Kitchen", "Kitchen\u00a0", {"value": "Kitchen"}, id="plain"),
        pytest.param(
            "Kitchen\u00a0", "Kitchen", {"value": "Kitchen\u00a0"}, id="padded"
        ),
        pytest.param(
            "Kitchen",
            "Kitchen\u00a0",
            {"value": "Kitchen\u00a0", "text": "kitchen"},
            id="spoken",
        ),
    ],
)
async def test_timers_with_exact_area_name(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    start_area_timer: Callable[[ar.AreaEntry], str],
    name: str,
    other_name: str,
    area_slot: dict[str, str],
) -> None:
    """An exact registered name wins when two names match after trimming."""
    other = start_area_timer(area_registry.async_create(other_name))
    target = start_area_timer(area_registry.async_create(name))
    manager = hass.data[TIMER_DATA]
    slots = {"area": area_slot}

    result = await intent.async_handle(hass, "test", intent.INTENT_TIMER_STATUS, slots)
    assert [timer[ATTR_DEVICE_ID] for timer in result.speech_slots["timers"]] == [
        manager.timers[target].device_id
    ]

    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_ALL_TIMERS, slots
    )
    assert result.speech_slots["canceled"] == 1
    assert set(manager.timers) == {other}


@pytest.mark.parametrize(
    ("kitchen", "alias"),
    [
        ("Kitchen", "Kitchen."),
        ("Kitchen.", "Kitchen"),
    ],
)
async def test_spoken_timer_area_name_before_alias(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    start_area_timer: Callable[[ar.AreaEntry], str],
    kitchen: str,
    alias: str,
) -> None:
    """Spoken area names take precedence over aliases despite punctuation."""
    den_timer = start_area_timer(area_registry.async_create("Den", aliases={alias}))
    start_area_timer(area_registry.async_create(kitchen))
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": alias, "text": "kitchen"}},
    )
    assert result.speech_slots["canceled"] == 1
    assert set(hass.data[TIMER_DATA].timers) == {den_timer}


@pytest.mark.parametrize("aliases", [False, True], ids=["names", "aliases"])
async def test_ambiguous_spoken_timer_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    start_area_timer: Callable[[ar.AreaEntry], str],
    aliases: bool,
) -> None:
    """Do not pick the first area with a shared spoken form."""
    first, second = "Kitchen!\t", "Kitchen!\u00a0"
    if aliases:
        first_area = area_registry.async_create("Den", aliases={first})
        second_area = area_registry.async_create("Study", aliases={second})
    else:
        first_area = area_registry.async_create(first)
        second_area = area_registry.async_create(second)
    timers = {start_area_timer(first_area), start_area_timer(second_area)}
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": first, "text": "kitchen"}},
    )
    assert result.speech_slots["canceled"] == 0
    assert set(hass.data[TIMER_DATA].timers) == timers


@pytest.mark.parametrize("area", ["\t", "Kitchen\u00a0"])
async def test_cancel_timers_with_blank_or_shared_alias(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    start_area_timer: Callable[[ar.AreaEntry], str],
    area: str,
) -> None:
    """A blank alias or a shared alias must not select a room after trimming."""
    timer = start_area_timer(area_registry.async_create("Kitchen", aliases={"\t"}))
    area_registry.async_create("Den", aliases={"Kitchen\u00a0"})
    area_registry.async_create("Study", aliases={"Kitchen\u00a0"})

    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_ALL_TIMERS, {"area": {"value": area}}
    )
    assert result.speech_slots["canceled"] == 0
    assert timer in hass.data[TIMER_DATA].timers


async def test_cancel_timers_with_padded_area_name(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    start_area_timer: Callable[[ar.AreaEntry], str],
) -> None:
    """A trimmed area name must take precedence over another area's alias."""
    manager = hass.data[TIMER_DATA]
    den_timer = start_area_timer(
        area_registry.async_create("Den", aliases={"\tKitchen\t"})
    )
    kitchen_timer = start_area_timer(area_registry.async_create("Kitchen\u00a0"))
    slots = {"area": {"value": "Kitchen"}}
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_ALL_TIMERS, slots
    )
    assert result.speech_slots["canceled"] == 1
    assert kitchen_timer not in manager.timers
    assert den_timer in manager.timers

    # Ambiguous names must not select the only active kitchen or fall back to the alias.
    other_timer = start_area_timer(area_registry.async_create("Kitchen\t"))
    result = await intent.async_handle(
        hass, "test", intent.INTENT_CANCEL_ALL_TIMERS, slots
    )
    assert result.speech_slots["canceled"] == 0
    assert set(manager.timers) == {den_timer, other_timer}

    # Assist can supply the first registered name for the same spoken text.
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": "Kitchen\t", "text": "kitchen"}},
    )
    assert result.speech_slots["canceled"] == 0
    assert set(manager.timers) == {den_timer, other_timer}


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "shared_alias",
    [
        pytest.param("downstairs", id="shared-alias"),
        pytest.param("downstairs\u00a0", id="trimmed-shared-alias"),
    ],
)
async def test_cancel_all_timers_area(
    hass: HomeAssistant,
    shared_alias: str,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test cancelling all timers in an area."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    area_kitchen = area_registry.async_create("kitchen", aliases={"downstairs"})
    device_kitchen = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "kitchen-device")},
    )
    device_registry.async_update_device(device_kitchen.id, area_id=area_kitchen.id)

    area_living_room = area_registry.async_create(
        "living room", aliases={shared_alias, "kitchen"}
    )
    device_living_room = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("test", "living_room-device")},
    )
    device_registry.async_update_device(
        device_living_room.id, area_id=area_living_room.id
    )

    started_event = asyncio.Event()
    num_timers = 3
    num_started = 0

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        nonlocal num_started

        if event_type == TimerEventType.STARTED:
            num_started += 1
            if num_started == num_timers:
                started_event.set()

    async_register_timer_handler(hass, device_kitchen.id, handle_timer)
    async_register_timer_handler(hass, device_living_room.id, handle_timer)

    # Start timers in different areas
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "pizza"}, "minutes": {"value": 10}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "tv"}, "minutes": {"value": 10}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_START_TIMER,
        {"name": {"value": "media"}, "minutes": {"value": 15}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE

    # Wait for all timers to start
    async with asyncio.timeout(1):
        await started_event.wait()

    # A shared alias must not cancel timers in either room.
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": "downstairs"}},
        device_id=device_kitchen.id,
    )
    assert result.speech_slots["canceled"] == 0

    # The kitchen name takes precedence over the living room alias.
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": "kitchen"}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.speech_slots.get("canceled", 0) == 1
    assert result.speech_slots.get("area") == "kitchen"

    # No timers should be running in kitchen
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": "kitchen"}},
        device_id=device_kitchen.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 0

    # The alias is still shared when only one room has timers.
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_CANCEL_ALL_TIMERS,
        {"area": {"value": "downstairs"}},
        device_id=device_kitchen.id,
    )
    assert result.speech_slots["canceled"] == 0

    # timers should be running in living room
    result = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_TIMER_STATUS,
        {"area": {"value": "living room"}},
        device_id=device_living_room.id,
    )
    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    timers = result.speech_slots.get("timers", [])
    assert len(timers) == 2


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("intent_type", "slots"),
    [
        pytest.param(
            intent.INTENT_PAUSE_TIMER, {"name": {"value": "tea"}}, id="pause-paused"
        ),
        pytest.param(
            intent.INTENT_UNPAUSE_TIMER,
            {"name": {"value": "pasta"}},
            id="resume-running",
        ),
    ],
)
async def test_named_timer_already_in_state(
    hass: HomeAssistant, intent_type: str, slots: dict[str, dict[str, str]]
) -> None:
    """Pausing a paused timer or resuming a running one leaves both timers alone."""
    manager = hass.data[TIMER_DATA]
    device_id = "test_device"
    async_register_timer_handler(hass, device_id, MagicMock())
    tea = manager.start_timer(device_id, None, 5, None, "en", name="tea")
    pasta = manager.start_timer(device_id, None, 10, None, "en", name="pasta")
    await manager.async_pause_timer(tea)

    result = await intent.async_handle(
        hass, "test", intent_type, slots, device_id=device_id
    )

    assert result.response_type is intent.IntentResponseType.ACTION_DONE
    assert not manager.timers[tea].is_active
    assert manager.timers[pasta].is_active


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("intent_type", "slots"),
    [
        pytest.param(
            intent.INTENT_PAUSE_TIMER, {"name": {"value": "soup"}}, id="unknown-name"
        ),
        pytest.param(
            intent.INTENT_CANCEL_TIMER,
            {"name": {"value": "pasta"}, "start_minutes": {"value": 5}},
            id="wrong-duration",
        ),
    ],
)
async def test_timer_must_match_all_explicit_constraints(
    hass: HomeAssistant, intent_type: str, slots: dict[str, dict[str, str | int]]
) -> None:
    """A timer that matches only some of the constraints is not used."""
    manager = hass.data[TIMER_DATA]
    device_id = "test_device"
    async_register_timer_handler(hass, device_id, MagicMock())
    tea = manager.start_timer(device_id, None, 5, None, "en", name="tea")
    pasta = manager.start_timer(device_id, None, 10, None, "en", name="pasta")
    await manager.async_pause_timer(tea)

    with pytest.raises(TimerNotFoundError):
        await intent.async_handle(hass, "test", intent_type, slots, device_id=device_id)

    assert not manager.timers[tea].is_active
    assert manager.timers[pasta].is_active
