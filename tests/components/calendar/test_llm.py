"""Tests for the calendar LLM tools platform."""

from datetime import date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from freezegun import freeze_time
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import calendar, llm as llm_component
from homeassistant.components.calendar import (
    CalendarEntityFeature,
    CalendarService,
    llm as calendar_llm,
)
from homeassistant.components.calendar.services import SERVICE_GET_EVENTS_SCHEMA
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import MockCalendarEntity

ENTITY_ID = "calendar.test_calendar"
LIST_EVENTS_TOOL = "calendar__list_events"
UPDATE_EVENT_TOOL = "calendar__update_event"
DELETE_EVENT_TOOL = "calendar__delete_event"
CALENDAR_1 = "calendar.calendar_1"
EVENT_UID = "calendar-event-uid-1"
TIME_ZONE = ZoneInfo("America/Regina")


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and expose a calendar."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "calendar", {})
    assert await async_setup_component(hass, "llm", {})
    hass.states.async_set(ENTITY_ID, "on", {"friendly_name": "Mock Calendar Name"})
    async_expose_entity(hass, "conversation", ENTITY_ID, True)
    await hass.async_block_till_done()


def _llm_context() -> llm.LLMContext:
    """Return an LLM context for the conversation assistant."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="*",
        assistant="conversation",
        device_id=None,
    )


async def test_get_tools_no_exposed_calendar(hass: HomeAssistant) -> None:
    """Test no calendar tool is offered when no calendar is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert "calendar__get_events" not in [tool.name for tool in result.tools]
    assert calendar_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert calendar_llm.async_get_tools(hass, _llm_context(), "other") is None


async def test_calendar_get_events_tool(hass: HomeAssistant) -> None:
    """Test the calendar get events tool is exposed and works via the platform."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(
        (tool for tool in result.tools if tool.name == "calendar__get_events"), None
    )
    assert tool is not None
    assert tool.parameters.schema["calendar"].container == ["Mock Calendar Name"]
    assert tool.title == "Get calendar events"
    assert tool.integration == calendar.DOMAIN
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    calls = async_mock_service(
        hass,
        domain=calendar.DOMAIN,
        service=CalendarService.GET_EVENTS,
        schema=SERVICE_GET_EVENTS_SCHEMA,
        response={
            ENTITY_ID: {
                "events": [
                    {
                        "start": "2025-09-17",
                        "end": "2025-09-18",
                        "summary": "Home Assistant 12th birthday",
                        "description": "",
                    },
                    {
                        "start": "2025-09-17T14:00:00-05:00",
                        "end": "2025-09-18T15:00:00-05:00",
                        "summary": "Champagne",
                        "description": "",
                    },
                ]
            }
        },
        supports_response=SupportsResponse.ONLY,
    )

    tool_input = llm.ToolInput(
        tool_name="calendar__get_events",
        tool_args={"calendar": "Mock Calendar Name", "range": "today"},
    )
    now = dt_util.now()
    with freeze_time(now):
        response = await tool.async_call(hass, tool_input, llm_context)

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == calendar.DOMAIN
    assert call.service == CalendarService.GET_EVENTS
    assert call.data == {
        "entity_id": [ENTITY_ID],
        "start_date_time": now,
        "end_date_time": dt_util.start_of_local_day(now) + timedelta(days=1),
    }

    assert response == llm.ToolResult(
        data={
            "events": [
                {
                    "start": "2025-09-17",
                    "end": "2025-09-18",
                    "summary": "Home Assistant 12th birthday",
                    "description": "",
                    "all_day": True,
                },
                {
                    "start": "2025-09-17T14:00:00-05:00",
                    "end": "2025-09-18T15:00:00-05:00",
                    "summary": "Champagne",
                    "description": "",
                },
            ]
        }
    )

    # The "week" range searches seven days out.
    calls.clear()
    tool_input.tool_args["range"] = "week"
    with freeze_time(now):
        await tool.async_call(hass, tool_input, llm_context)
    assert call.domain == calendar.DOMAIN
    assert calls[0].data["end_date_time"] == (
        dt_util.start_of_local_day(now) + timedelta(days=7)
    )


async def test_calendar_get_events_tool_not_found(hass: HomeAssistant) -> None:
    """Test the tool reports when the requested calendar no longer matches."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(tool for tool in result.tools if tool.name == "calendar__get_events")

    # Unexpose after the tool (and its calendar enum) was built, so the call-time
    # match no longer finds the calendar.
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    response = await tool.async_call(
        hass,
        llm.ToolInput(
            "calendar__get_events", {"calendar": "Mock Calendar Name", "range": "today"}
        ),
        llm_context,
    )
    assert response == llm.ToolResult(data={"error": "Calendar not found"}, error=True)


async def test_calendar_get_events_tool_uses_aliases(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test exposed calendar aliases are offered as valid tool values."""
    entry = entity_registry.async_get_or_create(
        "calendar", "test", "aliased", suggested_object_id="aliased"
    )
    entity_registry.async_update_entity(entry.entity_id, aliases={"Family Calendar"})
    hass.states.async_set(entry.entity_id, "on")
    async_expose_entity(hass, "conversation", entry.entity_id, True)

    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tool = next(tool for tool in result.tools if tool.name == "calendar__get_events")
    assert "Family Calendar" in tool.parameters.schema["calendar"].container


@pytest.fixture
async def calendar_entity(
    hass: HomeAssistant,
    set_time_zone: None,
    mock_setup_integration: None,
    config_entry: MockConfigEntry,
    test_entities: list[MockCalendarEntity],
) -> MockCalendarEntity:
    """Set up the test calendars and return the one that can change events."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    entity = test_entities[0]
    entity._attr_supported_features = (
        CalendarEntityFeature.UPDATE_EVENT | CalendarEntityFeature.DELETE_EVENT
    )
    entity.async_update_event = AsyncMock()
    entity.async_delete_event = AsyncMock()
    return entity


async def _async_call_tool(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> llm.ToolResult:
    """Call a tool of the Home Assistant API."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(
        hass, llm_context, llm.LLM_API_HOME_ASSISTANT
    )
    tool = next(tool for tool in result.tools if tool.name == tool_name)
    return await tool.async_call(hass, llm.ToolInput(tool_name, tool_args), llm_context)


async def test_home_assistant_api_tools(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test the tools of the Home Assistant API and their schemas."""
    result = calendar_llm.async_get_tools(
        hass, _llm_context(), llm.LLM_API_HOME_ASSISTANT
    )
    api = await llm.async_get_api(hass, "assist", _llm_context())

    assert result.prompt is None
    assert {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in result.tools
    } == snapshot


@pytest.mark.freeze_time("2026-12-30 12:00:00+00:00")
@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({}, id="default_span"),
        pytest.param(
            {"start_time": "2027-01-04T00:00:00", "end_time": "2027-01-08T00:00:00"},
            id="span",
        ),
        pytest.param(
            {"start_time": "2026-12-30T09:00:00", "end_time": "2026-12-30T10:00:00"},
            id="no_events",
        ),
    ],
)
async def test_list_events(
    hass: HomeAssistant,
    calendar_entity: MockCalendarEntity,
    snapshot: SnapshotAssertion,
    tool_args: dict[str, Any],
) -> None:
    """Test the events of a calendar are returned with their IDs."""
    calendar_entity.create_event(
        date(2027, 1, 5), date(2027, 1, 7), "Trip", uid="all-day-uid"
    )

    result = await _async_call_tool(
        hass, LIST_EVENTS_TOOL, {"entity_id": CALENDAR_1, **tool_args}
    )

    assert result == snapshot


@pytest.mark.freeze_time("2026-12-30 12:00:00+00:00")
async def test_list_events_truncated(
    hass: HomeAssistant, calendar_entity: MockCalendarEntity
) -> None:
    """Test the number of returned events has a limit."""
    calendar_entity.create_event(
        date(2027, 1, 5), date(2027, 1, 7), "Trip", uid="all-day-uid"
    )

    with patch("homeassistant.components.calendar.llm._MAX_EVENTS", 1):
        result = await _async_call_tool(
            hass, LIST_EVENTS_TOOL, {"entity_id": CALENDAR_1}
        )

    assert [event["summary"] for event in result.data["events"]] == ["Future Event"]
    assert result.data["truncated"] is True


@pytest.mark.usefixtures("calendar_entity")
@pytest.mark.parametrize(
    ("tool_name", "tool_args", "error"),
    [
        pytest.param(
            LIST_EVENTS_TOOL,
            {"entity_id": "calendar.unknown"},
            "Calendar 'calendar.unknown' not found.",
            id="list_not_found",
        ),
        pytest.param(
            LIST_EVENTS_TOOL,
            {"entity_id": CALENDAR_1, "start_time": "today"},
            "Invalid start_time",
            id="list_invalid_start_time",
        ),
        pytest.param(
            LIST_EVENTS_TOOL,
            {"entity_id": CALENDAR_1, "end_time": "tomorrow"},
            "Invalid end_time",
            id="list_invalid_end_time",
        ),
        pytest.param(
            LIST_EVENTS_TOOL,
            {
                "entity_id": CALENDAR_1,
                "start_time": "2027-01-02T00:00:00",
                "end_time": "2027-01-01T00:00:00",
            },
            "end_time must be after start_time",
            id="list_end_before_start",
        ),
        pytest.param(
            UPDATE_EVENT_TOOL,
            {
                "entity_id": "calendar.unknown",
                "uid": EVENT_UID,
                "summary": "New",
                "start": "2027-01-05",
                "end": "2027-01-06",
            },
            "Calendar 'calendar.unknown' not found.",
            id="update_not_found",
        ),
        pytest.param(
            UPDATE_EVENT_TOOL,
            {
                "entity_id": "calendar.calendar_2",
                "uid": EVENT_UID,
                "summary": "New",
                "start": "2027-01-05",
                "end": "2027-01-06",
            },
            "Calendar 'calendar.calendar_2' does not support this.",
            id="update_not_supported",
        ),
        pytest.param(
            DELETE_EVENT_TOOL,
            {"entity_id": "calendar.unknown", "uid": EVENT_UID},
            "Calendar 'calendar.unknown' not found.",
            id="delete_not_found",
        ),
        pytest.param(
            DELETE_EVENT_TOOL,
            {"entity_id": "calendar.calendar_2", "uid": EVENT_UID},
            "Calendar 'calendar.calendar_2' does not support this.",
            id="delete_not_supported",
        ),
    ],
)
async def test_event_tools_errors(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any], error: str
) -> None:
    """Test an error is raised for a calendar or a time span that cannot be used."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await _async_call_tool(hass, tool_name, tool_args)

    assert str(exc_info.value) == error


@pytest.mark.parametrize(
    ("tool_args", "event", "recurrence"),
    [
        pytest.param(
            {
                "summary": "Dentist",
                "start": "2027-01-05T10:00:00",
                "end": "2027-01-05T11:00:00",
            },
            {
                "summary": "Dentist",
                "dtstart": datetime(2027, 1, 5, 10, tzinfo=TIME_ZONE),
                "dtend": datetime(2027, 1, 5, 11, tzinfo=TIME_ZONE),
            },
            {"recurrence_id": None, "recurrence_range": None},
            id="date_time",
        ),
        pytest.param(
            {
                "summary": "",
                "start": "2027-01-05T10:00:00-06:00",
                "end": "2027-01-05T12:00:00-05:00",
            },
            {
                "summary": "",
                "dtstart": datetime(2027, 1, 5, 10, tzinfo=TIME_ZONE),
                "dtend": datetime(2027, 1, 5, 11, tzinfo=TIME_ZONE),
            },
            {"recurrence_id": None, "recurrence_range": None},
            id="untitled_different_offsets",
        ),
        pytest.param(
            {
                "summary": "Trip",
                "start": "2027-01-05",
                "end": "2027-01-07",
                "description": "Skiing",
                "location": "Alps",
                "rrule": "FREQ=YEARLY;COUNT=3",
                "recurrence_id": "20270105",
                "recurrence_range": "THISANDFUTURE",
            },
            {
                "summary": "Trip",
                "dtstart": date(2027, 1, 5),
                "dtend": date(2027, 1, 7),
                "description": "Skiing",
                "location": "Alps",
                "rrule": "FREQ=YEARLY;COUNT=3",
            },
            {"recurrence_id": "20270105", "recurrence_range": "THISANDFUTURE"},
            id="all_day_recurring",
        ),
    ],
)
async def test_update_event(
    hass: HomeAssistant,
    calendar_entity: MockCalendarEntity,
    tool_args: dict[str, Any],
    event: dict[str, Any],
    recurrence: dict[str, str | None],
) -> None:
    """Test an event is replaced."""
    result = await _async_call_tool(
        hass,
        UPDATE_EVENT_TOOL,
        {"entity_id": CALENDAR_1, "uid": EVENT_UID, **tool_args},
    )

    assert result == llm.ToolResult(data={"success": True})
    calendar_entity.async_update_event.assert_awaited_once_with(
        EVENT_UID, event, **recurrence
    )


@pytest.mark.parametrize(
    ("start", "end", "rrule"),
    [
        pytest.param("2027-01-05", "2027-01-06T10:00:00", None, id="mixed_types"),
        pytest.param("2027-01-05", "2027-01-04", None, id="end_before_start"),
        pytest.param("tomorrow", "2027-01-06", None, id="invalid_start"),
        pytest.param("2027-01-05", "2027-01-06", "DAILY", id="invalid_rrule"),
    ],
)
async def test_update_event_invalid_event(
    hass: HomeAssistant,
    calendar_entity: MockCalendarEntity,
    start: str,
    end: str,
    rrule: str | None,
) -> None:
    """Test an invalid event is rejected."""
    tool_args = {
        "entity_id": CALENDAR_1,
        "uid": EVENT_UID,
        "summary": "Trip",
        "start": start,
        "end": end,
        "rrule": rrule,
    }
    with pytest.raises(probatio.Invalid):
        await _async_call_tool(
            hass,
            UPDATE_EVENT_TOOL,
            {key: value for key, value in tool_args.items() if value is not None},
        )

    calendar_entity.async_update_event.assert_not_awaited()


@pytest.mark.parametrize(
    ("tool_args", "recurrence"),
    [
        pytest.param({}, {"recurrence_id": None, "recurrence_range": None}, id="event"),
        pytest.param(
            {"recurrence_id": "20270105"},
            {"recurrence_id": "20270105", "recurrence_range": None},
            id="occurrence",
        ),
        pytest.param(
            {"recurrence_id": "20270105", "recurrence_range": "THISANDFUTURE"},
            {"recurrence_id": "20270105", "recurrence_range": "THISANDFUTURE"},
            id="this_and_future",
        ),
    ],
)
async def test_delete_event(
    hass: HomeAssistant,
    calendar_entity: MockCalendarEntity,
    tool_args: dict[str, Any],
    recurrence: dict[str, str | None],
) -> None:
    """Test an event is deleted."""
    result = await _async_call_tool(
        hass,
        DELETE_EVENT_TOOL,
        {"entity_id": CALENDAR_1, "uid": EVENT_UID, **tool_args},
    )

    assert result == llm.ToolResult(data={"success": True})
    calendar_entity.async_delete_event.assert_awaited_once_with(EVENT_UID, **recurrence)


@pytest.mark.parametrize(
    ("tool_name", "tool_args", "method"),
    [
        pytest.param(
            UPDATE_EVENT_TOOL,
            {"summary": "Trip", "start": "2027-01-05", "end": "2027-01-06"},
            "async_update_event",
            id="update",
        ),
        pytest.param(DELETE_EVENT_TOOL, {}, "async_delete_event", id="delete"),
    ],
)
async def test_event_tools_recurrence_range_without_id(
    hass: HomeAssistant,
    calendar_entity: MockCalendarEntity,
    tool_name: str,
    tool_args: dict[str, Any],
    method: str,
) -> None:
    """Test a recurrence range without an occurrence is rejected."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await _async_call_tool(
            hass,
            tool_name,
            {
                "entity_id": CALENDAR_1,
                "uid": EVENT_UID,
                "recurrence_range": "THISANDFUTURE",
                **tool_args,
            },
        )

    assert str(exc_info.value) == "recurrence_range needs a recurrence_id."
    getattr(calendar_entity, method).assert_not_awaited()


@pytest.mark.parametrize(
    ("tool_name", "tool_args", "method", "error"),
    [
        pytest.param(
            UPDATE_EVENT_TOOL,
            {"summary": "Trip", "start": "2027-01-05", "end": "2027-01-06"},
            "async_update_event",
            "Cannot update the event: Bad recurrence",
            id="update",
        ),
        pytest.param(
            DELETE_EVENT_TOOL,
            {},
            "async_delete_event",
            "Cannot delete the event: Bad recurrence",
            id="delete",
        ),
    ],
)
async def test_event_tools_value_error(
    hass: HomeAssistant,
    calendar_entity: MockCalendarEntity,
    tool_name: str,
    tool_args: dict[str, Any],
    method: str,
    error: str,
) -> None:
    """Test a value that the calendar rejects gives an error."""
    getattr(calendar_entity, method).side_effect = ValueError("Bad recurrence")

    with pytest.raises(HomeAssistantError) as exc_info:
        await _async_call_tool(
            hass, tool_name, {"entity_id": CALENDAR_1, "uid": EVENT_UID, **tool_args}
        )

    assert str(exc_info.value) == error


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(LIST_EVENTS_TOOL, {}, id="list_no_entity"),
        pytest.param(
            LIST_EVENTS_TOOL, {"entity_id": "calendar"}, id="list_invalid_entity_id"
        ),
        pytest.param(
            UPDATE_EVENT_TOOL,
            {"entity_id": CALENDAR_1, "uid": EVENT_UID, "start": "2027-01-05"},
            id="update_no_summary_and_end",
        ),
        pytest.param(
            DELETE_EVENT_TOOL, {"entity_id": CALENDAR_1, "uid": " "}, id="delete_no_uid"
        ),
        pytest.param(
            DELETE_EVENT_TOOL,
            {"entity_id": CALENDAR_1, "uid": EVENT_UID, "recurrence_range": "ALL"},
            id="delete_invalid_recurrence_range",
        ),
    ],
)
async def test_event_tools_invalid_args(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments are rejected by the tool schemas."""
    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, tool_name, tool_args)
