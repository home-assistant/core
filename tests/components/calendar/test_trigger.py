"""Tests for the calendar automation.

The tests create calendar based automations, set up a fake set of calendar
events, then advance time to exercise that the automation is called. The
tests use a fixture that mocks out events returned by the calendar entity,
and create events using a relative time offset and then advance the clock
forward exercising the triggers.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import datetime as dt
from functools import partial
import logging
from typing import Any
from unittest.mock import patch
import zoneinfo

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
    mock_device_registry,
)
from pytest_homeassistant.components.common import assert_trigger_options_supported

from homeassistant.components import automation, calendar
from homeassistant.components.automation import AutomationService
from homeassistant.components.calendar.const import EVENT_LISTENER_DEBOUNCE_COOLDOWN
from homeassistant.components.calendar.trigger import (
    CONF_OFFSET_TYPE,
    EVENT_END,
    EVENT_START,
    OFFSET_TYPE_AFTER,
    OFFSET_TYPE_BEFORE,
    CalendarEventListener,
)
from homeassistant.const import (
    CONF_OFFSET,
    CONF_OPTIONS,
    CONF_PLATFORM,
    CONF_TARGET,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.trigger import async_validate_trigger_config
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import MockCalendarEntity

_LOGGER = logging.getLogger(__name__)


@pytest.mark.parametrize(
    ("trigger_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("calendar.event_started", {}, False, False),
        ("calendar.event_ended", {}, False, False),
    ],
)
async def test_calendar_trigger_options_validation(
    hass: HomeAssistant,
    trigger_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that calendar triggers support the expected options."""
    await assert_trigger_options_supported(
        hass,
        trigger_key,
        base_options,
        supports_behavior=supports_behavior,
        supports_duration=supports_duration,
    )


@dataclass
class TriggerFormat:
    """Abstraction for different trigger configuration formats."""

    id: str

    def get_platform(self, event_type: str) -> str:
        """Get the platform string for trigger payload assertions."""
        raise NotImplementedError

    def get_trigger_data(
        self, entity_id: str, event_type: str, offset: dt.timedelta | None = None
    ) -> dict[str, Any]:
        """Get the trigger configuration data."""
        raise NotImplementedError

    def get_expected_call_data(
        self, entity_id: str, event_type: str, calendar_event: dict[str, Any]
    ) -> dict[str, Any]:
        """Get the expected call data for assertion."""
        return {
            "platform": self.get_platform(event_type),
            "event": event_type,
            "entity_id": entity_id,
            "calendar_event": calendar_event,
        }


@dataclass
class LegacyTriggerFormat(TriggerFormat):
    """Legacy trigger format using platform: calendar with entity_id and event."""

    id: str = "legacy"

    def get_platform(self, event_type: str) -> str:
        """Get the platform string for trigger payload assertions."""
        return calendar.DOMAIN

    def get_trigger_data(
        self, entity_id: str, event_type: str, offset: dt.timedelta | None = None
    ) -> dict[str, Any]:
        """Get the trigger configuration data."""
        trigger_data: dict[str, Any] = {
            CONF_PLATFORM: calendar.DOMAIN,
            "entity_id": entity_id,
            "event": event_type,
        }
        if offset:
            trigger_data[CONF_OFFSET] = offset
        return trigger_data


@dataclass
class TargetTriggerFormat(TriggerFormat):
    """Target trigger format using event_started/ended."""

    id: str = "target"

    def get_platform(self, event_type: str) -> str:
        """Get the platform string for trigger payload assertions."""
        trigger_type = "event_started" if event_type == EVENT_START else "event_ended"
        return f"{calendar.DOMAIN}.{trigger_type}"

    def get_trigger_data(
        self, entity_id: str, event_type: str, offset: dt.timedelta | None = None
    ) -> dict[str, Any]:
        """Get the trigger configuration data."""
        trigger_type = "event_started" if event_type == EVENT_START else "event_ended"
        trigger_data: dict[str, Any] = {
            CONF_PLATFORM: f"{calendar.DOMAIN}.{trigger_type}",
            CONF_TARGET: {"entity_id": entity_id},
        }
        if offset:
            trigger_data[CONF_OPTIONS] = {CONF_OFFSET: offset}
        return trigger_data


@dataclass
class TargetOffsetTypeTriggerFormat(TargetTriggerFormat):
    """Target trigger format with a positive offset and an offset type."""

    id: str = "target_offset_type"

    def get_trigger_data(
        self, entity_id: str, event_type: str, offset: dt.timedelta | None = None
    ) -> dict[str, Any]:
        """Get the trigger configuration data."""
        trigger_data = super().get_trigger_data(entity_id, event_type)
        if offset:
            trigger_data[CONF_OPTIONS] = {
                CONF_OFFSET: abs(offset),
                CONF_OFFSET_TYPE: OFFSET_TYPE_BEFORE
                if offset < dt.timedelta(0)
                else OFFSET_TYPE_AFTER,
            }
        return trigger_data


TRIGGER_FORMATS = [LegacyTriggerFormat(), TargetTriggerFormat()]
TRIGGER_FORMAT_IDS = [fmt.id for fmt in TRIGGER_FORMATS]
OFFSET_TRIGGER_FORMATS = [*TRIGGER_FORMATS, TargetOffsetTypeTriggerFormat()]
OFFSET_TRIGGER_FORMAT_IDS = [fmt.id for fmt in OFFSET_TRIGGER_FORMATS]


@pytest.fixture(params=TRIGGER_FORMATS, ids=TRIGGER_FORMAT_IDS)
def trigger_format(request: pytest.FixtureRequest) -> TriggerFormat:
    """Fixture providing both trigger formats for parameterized tests."""
    return request.param


CALENDAR_ENTITY_ID = "calendar.calendar_2"

TEST_AUTOMATION_ACTION = {
    "service": "test.automation",
    "data": {
        "platform": "{{ trigger.platform }}",
        "event": "{{ trigger.event }}",
        "entity_id": "{{ trigger.entity_id }}",
        "calendar_event": "{{ trigger.calendar_event }}",
    },
}

# The trigger sets two alarms: One based on the next event and one
# to refresh the schedule. The test advances the time an arbitrary
# amount to trigger either type of event with a small jitter.
TEST_TIME_ADVANCE_INTERVAL = dt.timedelta(minutes=1)
TEST_UPDATE_INTERVAL = dt.timedelta(minutes=7)

TARGET_TEST_FIRST_START_CALL_DATA = [
    {
        "platform": "calendar.event_started",
        "event": "start",
        "entity_id": "calendar.calendar_1",
        "calendar_event": {
            "start": "2022-04-19T11:00:00+00:00",
            "end": "2022-04-19T11:30:00+00:00",
            "summary": "Event on Calendar 1",
            "all_day": False,
        },
    }
]
TARGET_TEST_SECOND_START_CALL_DATA = [
    {
        "platform": "calendar.event_started",
        "event": "start",
        "entity_id": "calendar.calendar_2",
        "calendar_event": {
            "start": "2022-04-19T11:15:00+00:00",
            "end": "2022-04-19T11:45:00+00:00",
            "summary": "Event on Calendar 2",
            "all_day": False,
        },
    }
]
TARGET_TEST_FIRST_END_CALL_DATA = [
    {
        "platform": "calendar.event_ended",
        "event": "end",
        "entity_id": "calendar.calendar_1",
        "calendar_event": {
            "start": "2022-04-19T11:00:00+00:00",
            "end": "2022-04-19T11:30:00+00:00",
            "summary": "Event on Calendar 1",
            "all_day": False,
        },
    }
]
TARGET_TEST_SECOND_END_CALL_DATA = [
    {
        "platform": "calendar.event_ended",
        "event": "end",
        "entity_id": "calendar.calendar_2",
        "calendar_event": {
            "start": "2022-04-19T11:15:00+00:00",
            "end": "2022-04-19T11:45:00+00:00",
            "summary": "Event on Calendar 2",
            "all_day": False,
        },
    }
]


class FakeSchedule:
    """Test fixture class for return events in a specific date range."""

    def __init__(self, hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
        """Initialize FakeSchedule."""
        self.hass = hass
        self.freezer = freezer

    async def fire_time(self, trigger_time: dt.datetime) -> None:
        """Fire an alarm and wait."""
        _LOGGER.debug("Firing alarm @ %s", dt_util.as_local(trigger_time))
        self.freezer.move_to(trigger_time)
        async_fire_time_changed(self.hass, trigger_time)
        await self.hass.async_block_till_done()

    async def fire_until(self, end: dt.datetime) -> None:
        """Simulate the passage of time by firing alarms until the time is reached."""
        end_utc = dt_util.as_utc(end)
        current_time = dt_util.as_utc(self.freezer())
        if (end_utc - current_time) > (TEST_UPDATE_INTERVAL * 2):
            # Jump ahead to right before the target alarm them to remove
            # unnecessary waiting, before advancing in smaller increments below.
            # This leaves time for multiple update intervals to refresh the set
            # of upcoming events
            await self.fire_time(end_utc - TEST_UPDATE_INTERVAL * 2)

        while dt_util.utcnow() < end_utc:
            self.freezer.tick(TEST_TIME_ADVANCE_INTERVAL)
            await self.fire_time(dt_util.utcnow())


@pytest.fixture
def fake_schedule(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> FakeSchedule:
    """Fixture that tests can use to make fake events."""

    # Setup start time for all tests
    freezer.move_to("2022-04-19 10:31:02+00:00")

    return FakeSchedule(hass, freezer)


@pytest.fixture(name="test_entity")
def mock_test_entity(test_entities: list[MockCalendarEntity]) -> MockCalendarEntity:
    """Fixture to expose the calendar entity used in tests."""
    return test_entities[1]


@pytest.fixture(name="setup_platform", autouse=True)
async def mock_setup_platform(
    hass: HomeAssistant,
    mock_setup_integration: None,
    config_entry: MockConfigEntry,
) -> None:
    """Fixture to setup platforms used in the test."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def target_calendars(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
):
    """Associate calendar entities with different targets.

    Sets up the following target structure:
    - area_both: An area containing both calendar entities
    - label_calendar_1: A label assigned to calendar 1 only
    - device_calendar_1: A device associated with calendar 1
    - device_calendar_2: A device associated with calendar 2
    - area_devices: An area containing both devices
    """
    area_both = area_registry.async_get_or_create("area_both_calendars")
    label_calendar_1 = label_registry.async_create("calendar_1_label")
    label_on_devices = label_registry.async_create("label_on_devices")

    device_calendar_1 = dr.DeviceEntry(
        config_entry_id="mock-config-entry",
        id="device_calendar_1",
        labels=[label_on_devices.label_id],
    )
    device_calendar_2 = dr.DeviceEntry(
        config_entry_id="mock-config-entry",
        id="device_calendar_2",
        labels=[label_on_devices.label_id],
    )
    mock_device_registry(
        hass,
        {
            device_calendar_1.id: device_calendar_1,
            device_calendar_2.id: device_calendar_2,
        },
    )

    # Associate calendar entities with targets
    entity_registry.async_update_entity(
        "calendar.calendar_1",
        area_id=area_both.id,
        labels={label_calendar_1.label_id},
        device_id=device_calendar_1.id,
    )
    entity_registry.async_update_entity(
        "calendar.calendar_2",
        area_id=area_both.id,
        device_id=device_calendar_2.id,
    )


@asynccontextmanager
async def create_automation(
    hass: HomeAssistant,
    trigger_format: TriggerFormat,
    event_type: str,
    offset: dt.timedelta | None = None,
) -> AsyncIterator[None]:
    """Register an automation using the specified trigger format."""
    trigger_data = trigger_format.get_trigger_data(
        CALENDAR_ENTITY_ID, event_type, offset
    )
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": event_type,
                "trigger": trigger_data,
                "action": TEST_AUTOMATION_ACTION,
                "mode": "queued",
            }
        },
    )
    await hass.async_block_till_done()

    try:
        yield
    finally:
        # Disable automation to cleanup lingering timers
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.TURN_OFF,
            {TargetKey.ENTITY_ID: f"automation.{event_type}"},
            blocking=True,
        )


@pytest.fixture
def calls_data(hass: HomeAssistant) -> Callable[[], list[dict[str, Any]]]:
    """Fixture to return payload data for automation calls."""
    service_calls = async_mock_service(hass, "test", "automation")

    def get_trigger_data() -> list[dict[str, Any]]:
        return [c.data for c in service_calls]

    return get_trigger_data


@pytest.fixture(autouse=True)
def mock_update_interval() -> Generator[None]:
    """Fixture to override the update interval for refreshing events."""
    with patch(
        "homeassistant.components.calendar.trigger.UPDATE_INTERVAL",
        new=TEST_UPDATE_INTERVAL,
    ):
        yield


async def test_event_start_trigger(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test the a calendar trigger based on start time."""
    event_data = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
        )

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


@pytest.mark.parametrize(
    "trigger_format", OFFSET_TRIGGER_FORMATS, ids=OFFSET_TRIGGER_FORMAT_IDS
)
@pytest.mark.parametrize(
    ("offset_delta"),
    [
        dt.timedelta(hours=-1),
        dt.timedelta(hours=1),
    ],
)
async def test_event_start_trigger_with_offset(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
    offset_delta: dt.timedelta,
) -> None:
    """Test the a calendar trigger based on start time with an offset."""
    event_data = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 12:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 12:30:00+00:00"),
    )
    async with create_automation(
        hass, trigger_format, EVENT_START, offset=offset_delta
    ):
        # No calls yet
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:55:00+00:00") + offset_delta,
        )
        assert len(calls_data()) == 0

        # Event has started w/ offset
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 12:05:00+00:00") + offset_delta,
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event_data
            )
        ]


async def test_event_end_trigger(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test the a calendar trigger based on end time."""
    event_data = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 12:00:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_END):
        # Event started, nothing should fire yet
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:10:00+00:00")
        )
        assert len(calls_data()) == 0

        # Event ends
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 12:10:00+00:00")
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_END, event_data
            )
        ]


@pytest.mark.parametrize(
    "trigger_format", OFFSET_TRIGGER_FORMATS, ids=OFFSET_TRIGGER_FORMAT_IDS
)
@pytest.mark.parametrize(
    ("offset_delta"),
    [
        dt.timedelta(hours=-1),
        dt.timedelta(hours=1),
    ],
)
async def test_event_end_trigger_with_offset(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
    offset_delta: dt.timedelta,
) -> None:
    """Test the a calendar trigger based on end time with an offset."""
    event_data = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 12:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 12:30:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_END, offset=offset_delta):
        # No calls yet
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 12:05:00+00:00") + offset_delta,
        )
        assert len(calls_data()) == 0

        # Event has started w/ offset
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 12:35:00+00:00") + offset_delta,
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_END, event_data
            )
        ]


async def test_calendar_trigger_with_no_events(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    trigger_format: TriggerFormat,
) -> None:
    """Test a calendar trigger setup  with no events."""

    async with (
        create_automation(hass, trigger_format, EVENT_START),
        create_automation(hass, trigger_format, EVENT_END),
    ):
        # No calls, at arbitrary times
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00")
        )
    assert len(calls_data()) == 0


async def test_multiple_start_events(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that a trigger fires for multiple events."""

    event_data1 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 10:45:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
    )
    event_data2 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00")
        )
    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data1
        ),
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data2
        ),
    ]


async def test_multiple_end_events(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that a trigger fires for multiple events."""

    event_data1 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 10:45:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
    )
    event_data2 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_END):
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00")
        )

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_END, event_data1
        ),
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_END, event_data2
        ),
    ]


async def test_multiple_events_sharing_start_time(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that a trigger fires for every event sharing a start time."""

    event_data1 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
    )
    event_data2 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:35:00+00:00")
        )

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data1
        ),
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data2
        ),
    ]


async def test_overlap_events(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that a trigger fires for events that overlap."""

    event_data1 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
    )
    event_data2 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:45:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:20:00+00:00")
        )

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data1
        ),
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data2
        ),
    ]


async def test_invalid_calendar_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test creating a trigger with an invalid calendar id."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "action": TEST_AUTOMATION_ACTION,
                "trigger": {
                    "platform": calendar.DOMAIN,
                    "entity_id": "invalid-calendar-id",
                },
            }
        },
    )
    await hass.async_block_till_done()
    assert "Entity ID invalid-calendar-id is an invalid entity ID" in caplog.text


async def test_legacy_entity_type(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test creating a trigger with an invalid calendar id."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "action": TEST_AUTOMATION_ACTION,
                "trigger": {
                    "platform": calendar.DOMAIN,
                    "entity_id": "calendar.calendar_4",
                },
            }
        },
    )
    await hass.async_block_till_done()
    assert "is not a calendar entity" in caplog.text


async def test_update_next_event(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test detection of a new event after initial trigger is setup."""

    event_data1 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        # No calls before event start
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 10:45:00+00:00")
        )
        assert len(calls_data()) == 0

        # Create a new event between now and when the event fires
        event_data2 = test_entity.create_event(
            start=dt.datetime.fromisoformat("2022-04-19 10:55:00+00:00"),
            end=dt.datetime.fromisoformat("2022-04-19 11:05:00+00:00"),
        )

        # Advance past the end of the events
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00")
        )
    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data2
        ),
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data1
        ),
    ]


async def test_update_missed(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that new events are missed if they arrive outside the update interval."""

    event_data1 = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        # Events are refreshed at t+TEST_UPDATE_INTERVAL minutes. A new event is
        # added, but the next update happens after the event is already over.
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 10:38:00+00:00")
        )
        assert len(calls_data()) == 0

        test_entity.create_event(
            start=dt.datetime.fromisoformat("2022-04-19 10:40:00+00:00"),
            end=dt.datetime.fromisoformat("2022-04-19 10:55:00+00:00"),
        )

        # Only the first event is returned
        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:05:00+00:00")
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event_data1
            ),
        ]


def _test_time(time: str) -> dt.datetime:
    """Return a datetime on the test day."""
    return dt.datetime.fromisoformat(f"2022-04-19 {time}+00:00")


def _create_departure(
    entity: MockCalendarEntity, start: dt.datetime, uid: str | None = None
) -> dict[str, Any]:
    """Create a one minute event."""
    return entity.create_event(
        start=start, end=start + dt.timedelta(minutes=1), summary="Departure", uid=uid
    )


def _move_departure(entity: MockCalendarEntity, start: dt.datetime) -> dict[str, Any]:
    """Move the departure and report that the events have changed."""
    entity.remove_event("Departure")
    event_data = _create_departure(entity, start)
    entity.async_update_event_listeners()
    return event_data


REFETCH_DELAY = dt.timedelta(seconds=EVENT_LISTENER_DEBOUNCE_COOLDOWN)


async def _wait_for_refetch(fake_schedule: FakeSchedule) -> None:
    """Let the triggers fetch the events again after a report."""
    await fake_schedule.fire_time(dt_util.utcnow() + REFETCH_DELAY)


def _start_refetch(fake_schedule: FakeSchedule) -> None:
    """Start the refetch after a report, without waiting for it to finish."""
    fake_schedule.freezer.tick(REFETCH_DELAY)
    async_fire_time_changed(fake_schedule.hass)


@pytest.mark.parametrize(
    ("event_type", "offset", "start_delta"),
    [
        pytest.param(EVENT_START, None, dt.timedelta(0), id="start"),
        pytest.param(EVENT_END, None, dt.timedelta(minutes=-1), id="end"),
        pytest.param(
            EVENT_START,
            dt.timedelta(hours=1),
            dt.timedelta(hours=-1),
            id="positive_offset",
        ),
        pytest.param(
            EVENT_END,
            dt.timedelta(hours=-1),
            dt.timedelta(minutes=59),
            id="negative_offset",
        ),
    ],
)
@pytest.mark.parametrize(
    ("initial_time", "updated_time"),
    [
        pytest.param("10:35:00", "10:35:00", id="unchanged"),
        pytest.param("10:35:00", "10:37:00", id="later_in_same_window"),
        pytest.param("10:35:00", "10:40:00", id="later_into_next_window"),
        pytest.param("10:39:00", "10:37:00", id="earlier_into_read_window"),
    ],
)
async def test_event_moved_after_read(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
    event_type: str,
    offset: dt.timedelta | None,
    start_delta: dt.timedelta,
    initial_time: str,
    updated_time: str,
) -> None:
    """Test that an event moved after its window was read fires once, when due."""
    _create_departure(test_entity, _test_time(initial_time) + start_delta)
    async with create_automation(hass, trigger_format, event_type, offset):
        # The first window, up to 10:38:02, is read when the automation is set up
        await fake_schedule.fire_until(_test_time("10:33:00"))
        event_data = _move_departure(
            test_entity, _test_time(updated_time) + start_delta
        )
        await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(
            _test_time(updated_time) - dt.timedelta(minutes=1)
        )
        assert calls_data() == []
        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, event_type, event_data
        )
    ]


async def test_event_added_after_read(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that an event added to a window that was already read fires."""
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))
        event_data = _move_departure(test_entity, _test_time("10:35:00"))
        await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_event_removed_after_read(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test that an event removed after its window was read does not fire."""
    _create_departure(test_entity, _test_time("10:35:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))
        test_entity.remove_event("Departure")
        test_entity.async_update_event_listeners()
        await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == []


async def test_event_moved_into_past_before_firing(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test an event moved to a time that has passed before it fired does not fire."""
    _create_departure(test_entity, _test_time("10:37:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:36:00"))
        _move_departure(test_entity, _test_time("10:35:00"))
        await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == []


@pytest.mark.parametrize(
    ("initial_start", "update_time", "updated_start"),
    [
        pytest.param("10:35:00", "10:36:00", "10:37:00", id="same_window"),
        pytest.param(
            "10:35:00", "10:36:00", "10:40:00", id="into_next_window_before_read"
        ),
        pytest.param("10:37:00", "10:39:00", "10:40:00", id="next_window"),
    ],
)
async def test_event_moved_later_after_firing(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
    initial_start: str,
    update_time: str,
    updated_start: str,
) -> None:
    """Test an event that fired and then moved later fires again."""
    event_data = _create_departure(test_entity, _test_time(initial_start))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time(update_time))
        moved_event_data = _move_departure(test_entity, _test_time(updated_start))
        await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        ),
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, moved_event_data
        ),
    ]


@pytest.mark.parametrize(
    "second_start",
    [
        pytest.param("10:37:00", id="same_window"),
        pytest.param("10:40:00", id="next_window"),
    ],
)
async def test_events_sharing_uid_fire_once_each(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
    second_start: str,
) -> None:
    """Test events sharing a uid without a recurrence id each fire once."""
    first = _create_departure(test_entity, _test_time("10:35:00"), uid="trip")
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:36:00"))

        # The calendar no longer returns the event that has started
        test_entity.remove_event("Departure")
        second = _create_departure(test_entity, _test_time(second_start), uid="trip")
        test_entity.async_update_event_listeners()
        await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(CALENDAR_ENTITY_ID, EVENT_START, first),
        trigger_format.get_expected_call_data(CALENDAR_ENTITY_ID, EVENT_START, second),
    ]


async def test_failed_refetch_keeps_events(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test queued events still fire when fetching them again fails."""
    event_data = _create_departure(test_entity, _test_time("10:35:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        test_entity.async_get_events.reset_mock()
        with patch.object(
            test_entity.async_get_events, "side_effect", HomeAssistantError
        ):
            test_entity.async_update_event_listeners()
            await _wait_for_refetch(fake_schedule)
        test_entity.async_get_events.assert_called_once()
        assert "Unexpected exception" not in caplog.text

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_state_write_does_not_refetch(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test writing state, or an event starting or ending, does not fetch events."""
    test_entity._attr_should_poll = False
    _create_departure(test_entity, _test_time("10:35:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        test_entity.async_get_events.reset_mock()
        test_entity.async_write_ha_state()
        await fake_schedule.fire_until(_test_time("10:37:00"))

        test_entity.async_get_events.assert_not_called()

    assert len(calls_data()) == 1


async def test_reports_share_refetch(
    hass: HomeAssistant,
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test reports within the cooldown share a fetch, until the trigger is removed."""
    _create_departure(test_entity, _test_time("10:35:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        test_entity.async_get_events.reset_mock()
        test_entity.async_update_event_listeners()
        test_entity.async_update_event_listeners()
        await _wait_for_refetch(fake_schedule)
        test_entity.async_get_events.assert_called_once()

        # Removing the trigger cancels a pending refetch
        test_entity.async_get_events.reset_mock()
        test_entity.async_update_event_listeners()

    await _wait_for_refetch(fake_schedule)
    test_entity.async_update_event_listeners()
    await _wait_for_refetch(fake_schedule)
    test_entity.async_get_events.assert_not_called()


class BlockedFetch:
    """Hold the next event fetch of a calendar until released."""

    def __init__(self, entity: MockCalendarEntity) -> None:
        """Hold the next fetch, returning the events as they were when called."""
        self._fetch = partial(MockCalendarEntity.async_get_events, entity)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        entity.async_get_events.side_effect = self._async_get_events

    async def _async_get_events(
        self, hass: HomeAssistant, start_date: dt.datetime, end_date: dt.datetime
    ) -> list[calendar.CalendarEvent]:
        events = await self._fetch(hass, start_date, end_date)
        if not self.started.is_set():
            self.started.set()
            await self.release.wait()
        return events


async def test_event_moved_during_refetch(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test an event moved while a refetch is fetching is fetched again."""
    _create_departure(test_entity, _test_time("10:35:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        blocked = BlockedFetch(test_entity)
        test_entity.async_update_event_listeners()
        _start_refetch(fake_schedule)
        async with asyncio.timeout(5):
            await blocked.started.wait()

        event_data = _move_departure(test_entity, _test_time("10:40:00"))
        # The next refetch waits for the one that is fetching
        _start_refetch(fake_schedule)
        await asyncio.sleep(0)
        blocked.release.set()
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_refetch_finishing_after_event_is_due(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test an event fires when a refetch finishes between its time and its alarm."""
    event_data = _create_departure(test_entity, _test_time("10:35:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:34:00"))

        blocked = BlockedFetch(test_entity)
        test_entity.async_update_event_listeners()
        _start_refetch(fake_schedule)
        async with asyncio.timeout(5):
            await blocked.started.wait()

        # The event is due before its alarm runs
        fake_schedule.freezer.move_to(_test_time("10:35:01"))
        blocked.release.set()
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_event_moved_while_next_window_is_read(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test an event moved while the next window is read is fetched again."""
    _create_departure(test_entity, _test_time("10:40:00"))
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        # The window starting at 10:38:02 is read
        blocked = BlockedFetch(test_entity)
        fake_schedule.freezer.move_to(_test_time("10:38:03"))
        async_fire_time_changed(hass, _test_time("10:38:03"))
        async with asyncio.timeout(5):
            await blocked.started.wait()
        event_data = _move_departure(test_entity, _test_time("10:42:00"))
        # The refetch waits for the read
        _start_refetch(fake_schedule)
        await asyncio.sleep(0)
        blocked.release.set()
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_event_moved_into_next_window_during_refetch(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test a refetch of a window that ended meanwhile does not lose events."""
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        blocked = BlockedFetch(test_entity)
        test_entity.async_update_event_listeners()
        _start_refetch(fake_schedule)
        async with asyncio.timeout(5):
            await blocked.started.wait()

        # The window starting at 10:38:02 is read during the refetch
        event_data = _create_departure(test_entity, _test_time("10:40:00"))
        fake_schedule.freezer.move_to(_test_time("10:38:03"))
        async_fire_time_changed(hass, _test_time("10:38:03"))
        await asyncio.sleep(0)
        blocked.release.set()
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


@asynccontextmanager
async def create_label_automation(
    hass: HomeAssistant,
    target: dict[str, str] | None = None,
) -> AsyncIterator[None]:
    """Register an automation triggered by the calendars of a target.

    By default the target is the calendar with the label.
    """
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": EVENT_START,
                "trigger": {
                    CONF_PLATFORM: "calendar.event_started",
                    CONF_TARGET: target or {TargetKey.LABEL_ID: "calendar_1_label"},
                },
                "action": TEST_AUTOMATION_ACTION,
                "mode": "queued",
            }
        },
    )
    await hass.async_block_till_done()
    yield
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: f"automation.{EVENT_START}"},
        blocking=True,
    )


async def _remove_label(entity_registry: er.EntityRegistry) -> None:
    """Remove the label from the calendar, which replaces the listener."""
    detached = asyncio.Event()
    detach = CalendarEventListener.async_detach

    def detach_and_signal(listener: CalendarEventListener) -> None:
        detach(listener)
        detached.set()

    with patch.object(CalendarEventListener, "async_detach", detach_and_signal):
        entity_registry.async_update_entity("calendar.calendar_1", labels=set())
        async with asyncio.timeout(5):
            await detached.wait()


@pytest.mark.usefixtures("target_calendars")
async def test_listener_replaced_during_refetch(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a refetch finishing after its listener was replaced does not fire."""
    calendar_1 = test_entities[0]
    _create_departure(calendar_1, _test_time("10:36:00"))
    async with create_label_automation(hass):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        blocked = BlockedFetch(calendar_1)
        calendar_1.async_update_event_listeners()
        _start_refetch(fake_schedule)
        async with asyncio.timeout(5):
            await blocked.started.wait()
        await _remove_label(entity_registry)
        # The event is due when the refetch finishes
        fake_schedule.freezer.move_to(_test_time("10:36:01"))
        blocked.release.set()
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == []


@pytest.mark.usefixtures("target_calendars")
async def test_listener_replaced_during_read(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a read finishing after its listener was replaced does not fire."""
    calendar_1 = test_entities[0]
    _create_departure(calendar_1, _test_time("10:40:00"))
    async with create_label_automation(hass):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        # The window starting at 10:38:02 is read
        blocked = BlockedFetch(calendar_1)
        fake_schedule.freezer.move_to(_test_time("10:38:03"))
        async_fire_time_changed(hass, _test_time("10:38:03"))
        async with asyncio.timeout(5):
            await blocked.started.wait()
        await _remove_label(entity_registry)
        blocked.release.set()
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == []


@pytest.mark.usefixtures("target_calendars")
async def test_listener_replaced_after_change_during_read(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test no alarm is left behind by a change reported during a read."""
    calendar_1 = test_entities[0]
    _create_departure(calendar_1, _test_time("10:40:00"))
    async with create_label_automation(hass):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        blocked = BlockedFetch(calendar_1)
        fake_schedule.freezer.move_to(_test_time("10:38:03"))
        async_fire_time_changed(hass, _test_time("10:38:03"))
        async with asyncio.timeout(5):
            await blocked.started.wait()
        _move_departure(calendar_1, _test_time("10:42:00"))
        # The refetch waits for the read
        _start_refetch(fake_schedule)
        await asyncio.sleep(0)
        blocked.release.set()
        await hass.async_block_till_done()
        await _remove_label(entity_registry)
        await hass.async_block_till_done()

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == []


async def test_reports_while_refetch_waits_share_fetch(
    hass: HomeAssistant,
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test reports made while a refetch waits for a slow fetch share one fetch."""
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        blocked = BlockedFetch(test_entity)
        test_entity.async_update_event_listeners()
        _start_refetch(fake_schedule)
        async with asyncio.timeout(5):
            await blocked.started.wait()

        test_entity.async_get_events.reset_mock()
        for _ in range(3):
            test_entity.async_update_event_listeners()
            _start_refetch(fake_schedule)
            await asyncio.sleep(0)
        blocked.release.set()
        await hass.async_block_till_done()

        test_entity.async_get_events.assert_called_once()


async def test_refresh_waiting_for_refetch_after_detach(
    hass: HomeAssistant,
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test a refresh that waited for a refetch does nothing after a detach."""
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        blocked = BlockedFetch(test_entity)
        test_entity.async_update_event_listeners()
        _start_refetch(fake_schedule)
        async with asyncio.timeout(5):
            await blocked.started.wait()

        # The refresh at 10:38:02 waits for the refetch
        fake_schedule.freezer.move_to(_test_time("10:38:03"))
        async_fire_time_changed(hass, _test_time("10:38:03"))
        await asyncio.sleep(0)

    test_entity.async_get_events.reset_mock()
    blocked.release.set()
    await hass.async_block_till_done()

    test_entity.async_get_events.assert_not_called()


@pytest.mark.usefixtures("target_calendars")
async def test_refetch_only_reporting_calendars(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
) -> None:
    """Test only reporting calendars are fetched again, each on its own."""
    calendar_1, calendar_2 = test_entities[:2]
    _create_departure(calendar_1, _test_time("10:35:00"))
    async with create_label_automation(
        hass, {TargetKey.AREA_ID: "area_both_calendars"}
    ):
        await fake_schedule.fire_until(_test_time("10:33:00"))

        calendar_1.async_get_events.reset_mock()
        calendar_2.async_get_events.reset_mock()
        calendar_1.async_update_event_listeners()
        await _wait_for_refetch(fake_schedule)
        calendar_1.async_get_events.assert_called_once()
        calendar_2.async_get_events.assert_not_called()

        # A calendar failing to fetch does not keep the other one's changes out
        calendar_1.remove_event("Departure")
        with patch.object(
            calendar_2.async_get_events, "side_effect", HomeAssistantError
        ):
            calendar_2.async_update_event_listeners()
            calendar_1.async_update_event_listeners()
            await _wait_for_refetch(fake_schedule)

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == []


async def test_refresh_replaces_pending_refetch(
    hass: HomeAssistant,
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test a refresh right after a report does not fetch its window again."""
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        fake_schedule.freezer.move_to(_test_time("10:38:01.400000"))
        test_entity.async_get_events.reset_mock()
        test_entity.async_update_event_listeners()
        # The window starting at 10:38:02 is read before the refetch is due
        await fake_schedule.fire_time(_test_time("10:38:01.500000"))
        await fake_schedule.fire_time(_test_time("10:38:05"))

        test_entity.async_get_events.assert_called_once()


async def test_failed_refresh_keeps_pending_refetch(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test a report right before a failed refresh still has its window read."""
    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        fake_schedule.freezer.move_to(_test_time("10:38:01.400000"))
        event_data = _create_departure(test_entity, _test_time("10:40:00"))
        test_entity.async_update_event_listeners()
        # The window starting at 10:38:02 fails to read before the refetch is due
        test_entity.async_get_events.side_effect = HomeAssistantError
        await fake_schedule.fire_time(_test_time("10:38:01.500000"))
        test_entity.async_get_events.side_effect = None
        await fake_schedule.fire_time(_test_time("10:38:05"))

        await fake_schedule.fire_until(_test_time("10:50:00"))

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_failed_refresh_after_detach(
    hass: HomeAssistant,
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test a refresh failing after a detach does not fetch the events again."""
    release = asyncio.Event()

    async def failing_fetch(*args: Any) -> list[calendar.CalendarEvent]:
        await release.wait()
        raise HomeAssistantError

    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(_test_time("10:37:00"))

        fake_schedule.freezer.move_to(_test_time("10:38:01.400000"))
        test_entity.async_update_event_listeners()
        # The window starting at 10:38:02 is read while the refetch is pending
        test_entity.async_get_events.side_effect = failing_fetch
        await fake_schedule.fire_time(_test_time("10:38:01.500000"))

    release.set()
    await hass.async_block_till_done()
    test_entity.async_get_events.side_effect = None
    test_entity.async_get_events.reset_mock()
    await fake_schedule.fire_time(_test_time("10:38:05"))

    test_entity.async_get_events.assert_not_called()


@pytest.mark.usefixtures("target_calendars", "fake_schedule")
async def test_calendar_added_to_target(
    hass: HomeAssistant,
    test_entities: list[MockCalendarEntity],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a calendar added to a target is read without reading the others again."""
    calendar_1, calendar_2 = test_entities[:2]
    async with create_label_automation(hass):
        calendar_1.async_get_events.reset_mock()
        calendar_2.async_get_events.reset_mock()

        entity_registry.async_update_entity(
            "calendar.calendar_2", labels={"calendar_1_label"}
        )
        await hass.async_block_till_done()

        calendar_1.async_get_events.assert_not_called()
        calendar_2.async_get_events.assert_called_once()


@pytest.mark.usefixtures("target_calendars", "fake_schedule")
async def test_calendar_removed_from_target_during_read(
    hass: HomeAssistant,
    test_entities: list[MockCalendarEntity],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the first read of a calendar removed from the target is cancelled."""
    calendar_2 = test_entities[1]
    async with create_label_automation(hass):
        blocked = BlockedFetch(calendar_2)
        entity_registry.async_update_entity(
            "calendar.calendar_2", labels={"calendar_1_label"}
        )
        async with asyncio.timeout(5):
            await blocked.started.wait()

        entity_registry.async_update_entity("calendar.calendar_2", labels=set())
        # The read is never released, so this only returns if it was cancelled
        async with asyncio.timeout(5):
            await hass.async_block_till_done()


@pytest.mark.usefixtures("target_calendars", "fake_schedule")
async def test_calendar_read_again_after_failed_first_read(
    hass: HomeAssistant,
    test_entities: list[MockCalendarEntity],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a target update reads a calendar again after its first read failed."""
    calendar_2 = test_entities[1]
    async with create_label_automation(hass):
        calendar_2.async_get_events.side_effect = HomeAssistantError
        entity_registry.async_update_entity(
            "calendar.calendar_2", labels={"calendar_1_label"}
        )
        await hass.async_block_till_done()

        calendar_2.async_get_events.side_effect = None
        calendar_2.async_get_events.reset_mock()
        entity_registry.async_update_entity(
            "calendar.calendar_2", labels={"calendar_1_label", "label_on_devices"}
        )
        await hass.async_block_till_done()

        calendar_2.async_get_events.assert_called_once()


async def test_failed_initial_read(
    hass: HomeAssistant,
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    trigger_format: TriggerFormat,
) -> None:
    """Test changes are not fetched for a trigger that failed to attach."""
    with patch.object(test_entity.async_get_events, "side_effect", HomeAssistantError):
        async with create_automation(hass, trigger_format, EVENT_START):
            test_entity.async_get_events.assert_called_once()
            test_entity.async_get_events.reset_mock()
            test_entity.async_update_event_listeners()
            await _wait_for_refetch(fake_schedule)
            test_entity.async_get_events.assert_not_called()


@pytest.mark.parametrize(
    ("create_data", "fire_time", "payload_data"),
    [
        (
            {
                "start": dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
                "end": dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
                "summary": "Summary",
            },
            dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
            {
                "summary": "Summary",
                "start": "2022-04-19T11:00:00+00:00",
                "end": "2022-04-19T11:30:00+00:00",
                "all_day": False,
            },
        ),
        (
            {
                "start": dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
                "end": dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
                "summary": "Summary",
                "description": "Description",
                "location": "Location",
            },
            dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
            {
                "summary": "Summary",
                "start": "2022-04-19T11:00:00+00:00",
                "end": "2022-04-19T11:30:00+00:00",
                "all_day": False,
                "description": "Description",
                "location": "Location",
            },
        ),
        (
            {
                "summary": "Summary",
                "start": dt.date.fromisoformat("2022-04-20"),
                "end": dt.date.fromisoformat("2022-04-21"),
            },
            dt.datetime.fromisoformat("2022-04-20 00:00:01-06:00"),
            {
                "summary": "Summary",
                "start": "2022-04-20",
                "end": "2022-04-21",
                "all_day": True,
            },
        ),
    ],
    ids=["basic", "more-fields", "all-day"],
)
async def test_event_payload(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    set_time_zone: None,
    trigger_format: TriggerFormat,
    create_data,
    fire_time,
    payload_data,
) -> None:
    """Test the fields in the calendar event payload are set."""
    test_entity.create_event(**create_data)
    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(fire_time)
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, payload_data
            )
        ]


async def test_trigger_timestamp_window_edge(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
) -> None:
    """Test that events in the edge of a scan are included."""
    freezer.move_to("2022-04-19 11:00:00+00:00")
    # Exactly at a TEST_UPDATE_INTERVAL boundary the start time,
    # making this excluded from the first window.
    event_data = test_entity.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:14:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:20:00+00:00")
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event_data
            )
        ]


async def test_event_start_trigger_dst(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
) -> None:
    """Test a calendar event trigger happening at the start of daylight savings time."""
    await hass.config.async_set_time_zone("America/Los_Angeles")
    tzinfo = zoneinfo.ZoneInfo("America/Los_Angeles")
    freezer.move_to("2023-03-12 01:00:00-08:00")

    # Before DST transition starts
    event1_data = test_entity.create_event(
        summary="Event 1",
        start=dt.datetime(2023, 3, 12, 1, 30, tzinfo=tzinfo),
        end=dt.datetime(2023, 3, 12, 1, 45, tzinfo=tzinfo),
    )
    # During DST transition (Clocks are turned forward at 2am to 3am)
    event2_data = test_entity.create_event(
        summary="Event 2",
        start=dt.datetime(2023, 3, 12, 2, 30, tzinfo=tzinfo),
        end=dt.datetime(2023, 3, 12, 2, 45, tzinfo=tzinfo),
    )
    # After DST transition has ended
    event3_data = test_entity.create_event(
        summary="Event 3",
        start=dt.datetime(2023, 3, 12, 3, 30, tzinfo=tzinfo),
        end=dt.datetime(2023, 3, 12, 3, 45, tzinfo=tzinfo),
    )
    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2023-03-12 05:00:00-08:00"),
        )

        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event1_data
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event2_data
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event3_data
            ),
        ]


async def test_event_start_trigger_dst_fall_back(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
) -> None:
    """Test calendar event triggers across the end of daylight saving time."""
    await hass.config.async_set_time_zone("America/Los_Angeles")
    tzinfo = zoneinfo.ZoneInfo("America/Los_Angeles")
    freezer.move_to("2023-11-05 01:00:00-07:00")

    # First 1am hour before clocks fall back (01:30 PDT / 08:30 UTC)
    event1_data = test_entity.create_event(
        summary="Event 1",
        start=dt.datetime(2023, 11, 5, 1, 30, tzinfo=tzinfo, fold=0),
        end=dt.datetime(2023, 11, 5, 1, 45, tzinfo=tzinfo, fold=0),
    )
    # Just before clocks fall back at 2am -> 1am (01:58 PDT / 08:58 UTC)
    event2_data = test_entity.create_event(
        summary="Event 2",
        start=dt.datetime(2023, 11, 5, 1, 58, tzinfo=tzinfo, fold=0),
        end=dt.datetime(2023, 11, 5, 1, 59, tzinfo=tzinfo, fold=0),
    )
    # Repeated 1am hour after clocks fall back (01:15 PST / 09:15 UTC)
    event3_data = test_entity.create_event(
        summary="Event 3",
        start=dt.datetime(2023, 11, 5, 1, 15, tzinfo=tzinfo, fold=1),
        end=dt.datetime(2023, 11, 5, 1, 30, tzinfo=tzinfo, fold=1),
    )
    # Later in the repeated 1am hour, with earlier wall time than Event 2 (01:57 PST / 09:57 UTC)
    event4_data = test_entity.create_event(
        summary="Event 4",
        start=dt.datetime(2023, 11, 5, 1, 57, tzinfo=tzinfo, fold=1),
        end=dt.datetime(2023, 11, 5, 1, 59, tzinfo=tzinfo, fold=1),
    )
    # After the repeated hour ends (02:15 PST / 10:15 UTC)
    event5_data = test_entity.create_event(
        summary="Event 5",
        start=dt.datetime(2023, 11, 5, 2, 15, tzinfo=tzinfo),
        end=dt.datetime(2023, 11, 5, 2, 30, tzinfo=tzinfo),
    )

    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 35, tzinfo=tzinfo, fold=0),
        )
        assert [c["calendar_event"]["summary"] for c in calls_data()] == ["Event 1"]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 59, tzinfo=tzinfo, fold=0),
        )
        assert [c["calendar_event"]["summary"] for c in calls_data()] == [
            "Event 1",
            "Event 2",
        ]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 20, tzinfo=tzinfo, fold=1),
        )
        assert [c["calendar_event"]["summary"] for c in calls_data()] == [
            "Event 1",
            "Event 2",
            "Event 3",
        ]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 59, tzinfo=tzinfo, fold=1),
        )
        assert [c["calendar_event"]["summary"] for c in calls_data()] == [
            "Event 1",
            "Event 2",
            "Event 3",
            "Event 4",
        ]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 2, 20, tzinfo=tzinfo),
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event1_data
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event2_data
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event3_data
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event4_data
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event5_data
            ),
        ]


async def test_event_start_trigger_dst_fall_back_same_window(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
) -> None:
    """Test ordering of opposite-fold events queued within a single scan window."""
    await hass.config.async_set_time_zone("America/Los_Angeles")
    tzinfo = zoneinfo.ZoneInfo("America/Los_Angeles")
    # Initial 7-minute scan [01:55 PDT, 01:02 PST) spans the 2am -> 1am transition
    freezer.move_to("2023-11-05 01:55:00-07:00")

    pdt_event = test_entity.create_event(
        summary="PDT Event",
        start=dt.datetime(2023, 11, 5, 1, 58, tzinfo=tzinfo, fold=0),
        end=dt.datetime(2023, 11, 5, 1, 59, tzinfo=tzinfo, fold=0),
    )
    pst_event = test_entity.create_event(
        summary="PST Event",
        start=dt.datetime(2023, 11, 5, 1, 1, tzinfo=tzinfo, fold=1),
        end=dt.datetime(2023, 11, 5, 1, 10, tzinfo=tzinfo, fold=1),
    )

    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 59, tzinfo=tzinfo, fold=0),
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, pdt_event
            ),
        ]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 2, tzinfo=tzinfo, fold=1),
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, pdt_event
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, pst_event
            ),
        ]


@pytest.mark.parametrize(
    ("event_start", "event_end", "offset_delta", "before_fire", "after_fire"),
    [
        pytest.param(
            "2023-11-05T01:45:00-07:00",
            "2023-11-05T01:55:00-07:00",
            dt.timedelta(minutes=30),
            "2023-11-05T01:10:00-08:00",
            "2023-11-05T01:20:00-08:00",
            id="after_across_fall_back",
        ),
        pytest.param(
            "2023-11-05T01:15:00-08:00",
            "2023-11-05T01:30:00-08:00",
            dt.timedelta(minutes=-30),
            "2023-11-05T01:40:00-07:00",
            "2023-11-05T01:50:00-07:00",
            id="before_across_fall_back",
        ),
        pytest.param(
            "2023-11-05T02:15:00-08:00",
            "2023-11-05T02:30:00-08:00",
            dt.timedelta(minutes=-30),
            "2023-11-05T01:40:00-08:00",
            "2023-11-05T01:50:00-08:00",
            id="after_transition_offset_into_fold",
        ),
    ],
)
async def test_event_start_trigger_dst_fall_back_with_offset(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
    event_start: str,
    event_end: str,
    offset_delta: dt.timedelta,
    before_fire: str,
    after_fire: str,
) -> None:
    """Test calendar event trigger offsets across the end of daylight saving time."""
    await hass.config.async_set_time_zone("America/Los_Angeles")
    freezer.move_to("2023-11-05 00:30:00-07:00")

    event_data = test_entity.create_event(
        summary="Event with offset",
        start=dt_util.as_local(dt.datetime.fromisoformat(event_start)),
        end=dt_util.as_local(dt.datetime.fromisoformat(event_end)),
    )

    async with create_automation(
        hass, trigger_format, EVENT_START, offset=offset_delta
    ):
        await fake_schedule.fire_until(
            dt_util.as_local(dt.datetime.fromisoformat(before_fire))
        )
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(
            dt_util.as_local(dt.datetime.fromisoformat(after_fire))
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, event_data
            )
        ]


async def test_event_start_trigger_all_day_and_timed_dst_fall_back(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
) -> None:
    """Test ordering of all-day and timed events across local midnight and DST fall-back."""
    await hass.config.async_set_time_zone("America/Los_Angeles")
    tzinfo = zoneinfo.ZoneInfo("America/Los_Angeles")
    # At 23:00 PDT on Nov 4, UTC is already 2023-11-05 06:00Z
    freezer.move_to("2023-11-04 23:00:00-07:00")

    saturday_late = test_entity.create_event(
        summary="Saturday Late",
        start=dt.datetime(2023, 11, 4, 23, 30, tzinfo=tzinfo),
        end=dt.datetime(2023, 11, 4, 23, 45, tzinfo=tzinfo),
    )
    sunday_all_day = test_entity.create_event(
        summary="Sunday All Day",
        start=dt.date(2023, 11, 5),
        end=dt.date(2023, 11, 6),
    )
    sunday_pdt = test_entity.create_event(
        summary="Sunday 1:30 PDT",
        start=dt.datetime(2023, 11, 5, 1, 30, tzinfo=tzinfo, fold=0),
        end=dt.datetime(2023, 11, 5, 1, 45, tzinfo=tzinfo, fold=0),
    )
    sunday_pst = test_entity.create_event(
        summary="Sunday 1:15 PST",
        start=dt.datetime(2023, 11, 5, 1, 15, tzinfo=tzinfo, fold=1),
        end=dt.datetime(2023, 11, 5, 1, 30, tzinfo=tzinfo, fold=1),
    )

    async with create_automation(hass, trigger_format, EVENT_START):
        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 4, 23, 50, tzinfo=tzinfo),
        )
        assert [c["calendar_event"]["summary"] for c in calls_data()] == [
            "Saturday Late"
        ]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 0, 5, tzinfo=tzinfo),
        )
        assert [c["calendar_event"]["summary"] for c in calls_data()] == [
            "Saturday Late",
            "Sunday All Day",
        ]

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 1, 20, tzinfo=tzinfo, fold=1),
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, saturday_late
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, sunday_all_day
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, sunday_pdt
            ),
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_START, sunday_pst
            ),
        ]


async def test_event_end_trigger_all_day_dst_fall_back(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entity: MockCalendarEntity,
    freezer: FrozenDateTimeFactory,
    trigger_format: TriggerFormat,
) -> None:
    """Test all-day event end trigger fires at local midnight after a 25-hour DST fall-back day."""
    await hass.config.async_set_time_zone("America/Los_Angeles")
    tzinfo = zoneinfo.ZoneInfo("America/Los_Angeles")
    freezer.move_to("2023-11-05 22:50:00-08:00")

    sunday_all_day = test_entity.create_event(
        summary="Sunday All Day",
        start=dt.date(2023, 11, 5),
        end=dt.date(2023, 11, 6),
    )

    async with create_automation(hass, trigger_format, EVENT_END):
        # 24 real hours after 2023-11-05 00:00-07:00 is 23:00-08:00; end must wait for local midnight
        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 5, 23, 10, tzinfo=tzinfo),
        )
        assert len(calls_data()) == 0

        await fake_schedule.fire_until(
            dt.datetime(2023, 11, 6, 0, 5, tzinfo=tzinfo),
        )
        assert calls_data() == [
            trigger_format.get_expected_call_data(
                CALENDAR_ENTITY_ID, EVENT_END, sunday_all_day
            ),
        ]


async def test_config_entry_reload(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
    config_entry: MockConfigEntry,
    trigger_format: TriggerFormat,
) -> None:
    """Test the a calendar trigger after a config entry reload.

    This sets ups a config entry, sets up an automation for an entity in that
    config entry, then reloads the config entry. This reproduces a bug where
    the automation kept a reference to the specific entity which would be
    invalid after a config entry was reloaded.
    """
    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        assert await hass.config_entries.async_reload(config_entry.entry_id)

        # Ensure the reloaded entity has events upcoming.
        test_entity = test_entities[1]
        event_data = test_entity.create_event(
            start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
            end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
        )

        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
        )

    assert calls_data() == [
        trigger_format.get_expected_call_data(
            CALENDAR_ENTITY_ID, EVENT_START, event_data
        )
    ]


async def test_config_entry_unload(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    trigger_format: TriggerFormat,
) -> None:
    """Test an automation that references a calendar entity that is unloaded."""
    async with create_automation(hass, trigger_format, EVENT_START):
        assert len(calls_data()) == 0

        assert await hass.config_entries.async_unload(config_entry.entry_id)

        await fake_schedule.fire_until(
            dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
        )

    assert "Entity does not exist calendar.calendar_2" in caplog.text


@pytest.mark.usefixtures("target_calendars")
@pytest.mark.parametrize(
    (
        "trigger_target_conf",
        "first_start_call_data",
        "first_end_call_data",
        "second_start_call_data",
        "second_end_call_data",
    ),
    [
        ({}, [], [], [], []),
        (
            {TargetKey.ENTITY_ID: "calendar.calendar_2"},
            [],
            [],
            TARGET_TEST_SECOND_START_CALL_DATA,
            TARGET_TEST_SECOND_END_CALL_DATA,
        ),
        (
            {TargetKey.ENTITY_ID: ["calendar.calendar_1", "calendar.calendar_2"]},
            TARGET_TEST_FIRST_START_CALL_DATA,
            TARGET_TEST_FIRST_END_CALL_DATA,
            TARGET_TEST_SECOND_START_CALL_DATA,
            TARGET_TEST_SECOND_END_CALL_DATA,
        ),
        (
            {TargetKey.AREA_ID: "area_both_calendars"},
            TARGET_TEST_FIRST_START_CALL_DATA,
            TARGET_TEST_FIRST_END_CALL_DATA,
            TARGET_TEST_SECOND_START_CALL_DATA,
            TARGET_TEST_SECOND_END_CALL_DATA,
        ),
        (
            {TargetKey.LABEL_ID: "calendar_1_label"},
            TARGET_TEST_FIRST_START_CALL_DATA,
            TARGET_TEST_FIRST_END_CALL_DATA,
            [],
            [],
        ),
        (
            {TargetKey.DEVICE_ID: "device_calendar_1"},
            TARGET_TEST_FIRST_START_CALL_DATA,
            TARGET_TEST_FIRST_END_CALL_DATA,
            [],
            [],
        ),
        (
            {TargetKey.DEVICE_ID: "device_calendar_2"},
            [],
            [],
            TARGET_TEST_SECOND_START_CALL_DATA,
            TARGET_TEST_SECOND_END_CALL_DATA,
        ),
        (
            {TargetKey.LABEL_ID: "label_on_devices"},
            TARGET_TEST_FIRST_START_CALL_DATA,
            TARGET_TEST_FIRST_END_CALL_DATA,
            TARGET_TEST_SECOND_START_CALL_DATA,
            TARGET_TEST_SECOND_END_CALL_DATA,
        ),
    ],
)
async def test_trigger_with_targets(
    hass: HomeAssistant,
    calls_data: Callable[[], list[dict[str, Any]]],
    fake_schedule: FakeSchedule,
    test_entities: list[MockCalendarEntity],
    trigger_target_conf: dict[str, Any],
    first_start_call_data: list[dict[str, Any]],
    first_end_call_data: list[dict[str, Any]],
    second_start_call_data: list[dict[str, Any]],
    second_end_call_data: list[dict[str, Any]],
) -> None:
    """Test that triggers fire for multiple calendar entities with target selector."""
    calendar_1 = test_entities[0]
    calendar_2 = test_entities[1]

    calendar_1.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:00:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:30:00+00:00"),
        summary="Event on Calendar 1",
    )
    calendar_2.create_event(
        start=dt.datetime.fromisoformat("2022-04-19 11:15:00+00:00"),
        end=dt.datetime.fromisoformat("2022-04-19 11:45:00+00:00"),
        summary="Event on Calendar 2",
    )

    trigger_start = {
        CONF_PLATFORM: "calendar.event_started",
        CONF_TARGET: {**trigger_target_conf},
    }
    trigger_end = {
        CONF_PLATFORM: "calendar.event_ended",
        CONF_TARGET: {**trigger_target_conf},
    }

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "start_trigger",
                    "trigger": trigger_start,
                    "action": TEST_AUTOMATION_ACTION,
                    "mode": "queued",
                },
                {
                    "alias": "end_trigger",
                    "trigger": trigger_end,
                    "action": TEST_AUTOMATION_ACTION,
                    "mode": "queued",
                },
            ]
        },
    )
    await hass.async_block_till_done()

    assert len(calls_data()) == 0

    # Advance past first event start
    await fake_schedule.fire_until(
        dt.datetime.fromisoformat("2022-04-19 11:10:00+00:00")
    )
    assert calls_data() == first_start_call_data

    # Advance past second event start
    await fake_schedule.fire_until(
        dt.datetime.fromisoformat("2022-04-19 11:20:00+00:00")
    )
    assert calls_data() == first_start_call_data + second_start_call_data

    # Advance past first event end
    await fake_schedule.fire_until(
        dt.datetime.fromisoformat("2022-04-19 11:40:00+00:00")
    )
    assert (
        calls_data()
        == first_start_call_data + second_start_call_data + first_end_call_data
    )

    # Advance past second event end
    await fake_schedule.fire_until(
        dt.datetime.fromisoformat("2022-04-19 11:50:00+00:00")
    )
    assert (
        calls_data()
        == first_start_call_data
        + second_start_call_data
        + first_end_call_data
        + second_end_call_data
    )

    # Disable automations to cleanup lingering timers
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: "automation.start_trigger"},
        blocking=True,
    )
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: "automation.end_trigger"},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"platform": "calendar", "entity_id": "calendar.x", "event": "bad"},
            [([0, "event"], "value must be one of ['end', 'start'] at '[0].event'")],
            id="top_level",
        ),
        pytest.param(
            {
                "platform": "calendar",
                "entity_id": "calendar.x",
                "event": "bad",
                "offset": "bad",
            },
            [
                ([0, "event"], "value must be one of ['end', 'start'] at '[0].event'"),
                (
                    [0, "offset"],
                    "offset bad should be format 'HH:MM', 'HH:MM:SS' or 'HH:MM:SS.F' at '[0].offset'",
                ),
            ],
            id="top_level_multiple",
        ),
        pytest.param(
            {
                "platform": "calendar",
                "options": {"entity_id": "calendar.x", "event": "bad"},
            },
            [
                (
                    [0, "options", "event"],
                    "value must be one of ['end', 'start'] at '[0].options.event'",
                )
            ],
            id="options",
        ),
    ],
)
async def test_legacy_trigger_error_paths(
    hass: HomeAssistant,
    config: dict[str, Any],
    expected_errors: list[tuple[list[Any], str]],
) -> None:
    """Test errors are reported where the fields were set."""
    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_trigger_config(hass, [config])

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors
