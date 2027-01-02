"""LLM tools for the calendar integration."""

from datetime import date, datetime, timedelta
from operator import attrgetter
from typing import Any, cast, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er, intent
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    parse_datetime_as_utc,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from . import WEBSOCKET_EVENT_SCHEMA
from .const import (
    DATA_COMPONENT,
    DOMAIN,
    EVENT_DESCRIPTION,
    EVENT_END,
    EVENT_LOCATION,
    EVENT_RRULE,
    EVENT_START,
    EVENT_SUMMARY,
    CalendarEntityFeature,
    CalendarService,
)
from .entity import CalendarEntity, CalendarEvent

_MAX_EVENTS = 100
_DEFAULT_SPAN = timedelta(days=7)

_NON_EMPTY_STRING = probatio.All(str, probatio.Strip, probatio.NonEmpty())
# The event schema rejects a start and an end with different UTC offsets.
_EVENT_TIME = probatio.Any(cv.date, probatio.All(cv.datetime, dt_util.as_local))
_OPTIONAL_EVENT_FIELDS = (
    "uid",
    "recurrence_id",
    "rrule",
    "description",
    "location",
    "status",
)
_EVENT_ID_PARAMETERS = {
    probatio.Required(
        "entity_id", description="The entity ID of the calendar."
    ): cv.entity_id,
    probatio.Required(
        "uid", description="The uid of the event, from calendar__list_events."
    ): _NON_EMPTY_STRING,
    probatio.Optional(
        "recurrence_id",
        description=(
            "The recurrence_id of one occurrence of a recurring event. Without "
            "it, the tool changes the whole series."
        ),
    ): _NON_EMPTY_STRING,
    probatio.Optional(
        "recurrence_range",
        description=(
            "Use 'THISANDFUTURE' with recurrence_id to also change all later "
            "occurrences."
        ),
    ): probatio.In(["THISANDFUTURE"]),
}


def _get_entity(
    hass: HomeAssistant, entity_id: str, feature: CalendarEntityFeature | None = None
) -> CalendarEntity:
    """Return a calendar entity that supports the feature."""
    if (entity := hass.data[DATA_COMPONENT].get_entity(entity_id)) is None:
        raise HomeAssistantError(f"Calendar '{entity_id}' not found.")
    if feature and not (entity.supported_features or 0) & feature:
        raise HomeAssistantError(f"Calendar '{entity_id}' does not support this.")
    return entity


def _check_recurrence(args: dict[str, Any]) -> None:
    """Raise if the recurrence range has no occurrence to start from."""
    if "recurrence_range" in args and "recurrence_id" not in args:
        raise HomeAssistantError("recurrence_range needs a recurrence_id.")


def _format_time(value: date | datetime) -> str:
    """Return a date, or a date and time in local time."""
    if isinstance(value, datetime):
        return dt_util.as_local(value).isoformat()
    return value.isoformat()


def _format_event(event: CalendarEvent) -> JsonObjectType:
    """Format a calendar event for LLM consumption."""
    result: JsonObjectType = {
        "summary": event.summary,
        "start": _format_time(event.start),
        "end": _format_time(event.end),
        "all_day": event.all_day,
    }
    for field in _OPTIONAL_EVENT_FIELDS:
        if value := getattr(event, field):
            result[field] = str(value)
    return result


class ListEventsTool(Tool):
    """LLM Tool to list the events of a calendar with their IDs."""

    name = "calendar__list_events"
    title = "List calendar events"
    description = (
        "List the events of a calendar in a time span, with the 'uid' that "
        "calendar__update_event and calendar__delete_event need. "
        "'can_update_events' and 'can_delete_events' tell if the calendar "
        "supports these tools. Each occurrence "
        "of a recurring event has the same 'uid' and its own 'recurrence_id'. "
        "'end' is exclusive: an all-day event ends on the day after its last "
        f"day. Returns at most {_MAX_EVENTS} events. When truncated is set, use a "
        "shorter time span."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entity_id", description="The entity ID of the calendar."
            ): cv.entity_id,
            probatio.Optional(
                "start_time",
                description=(
                    "Start of the time span as ISO 8601 datetime. Local time is "
                    "used when no UTC offset is given (default: now)."
                ),
            ): str,
            probatio.Optional(
                "end_time",
                description=(
                    "End of the time span as ISO 8601 datetime. Local time is "
                    "used when no UTC offset is given (default: 7 days after "
                    "start_time)."
                ),
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the events of the calendar."""
        args = self.parameters(tool_input.tool_args)
        entity = _get_entity(hass, args["entity_id"])
        start = (
            parse_datetime_as_utc(args["start_time"])
            if "start_time" in args
            else dt_util.utcnow()
        )
        if start is None:
            raise HomeAssistantError("Invalid start_time")
        end = (
            parse_datetime_as_utc(args["end_time"])
            if "end_time" in args
            else start + _DEFAULT_SPAN
        )
        if end is None:
            raise HomeAssistantError("Invalid end_time")
        if end <= start:
            raise HomeAssistantError("end_time must be after start_time")

        events = await entity.async_get_events(
            hass, dt_util.as_local(start), dt_util.as_local(end)
        )
        features = entity.supported_features or 0
        result: JsonObjectType = {
            "can_update_events": bool(features & CalendarEntityFeature.UPDATE_EVENT),
            "can_delete_events": bool(features & CalendarEntityFeature.DELETE_EVENT),
            "events": list[JsonValueType](
                _format_event(event) for event in events[:_MAX_EVENTS]
            ),
        }
        if len(events) > _MAX_EVENTS:
            result["truncated"] = True
        return ToolResult(data=result)


class UpdateEventTool(Tool):
    """LLM Tool to update an event of a calendar."""

    name = "calendar__update_event"
    title = "Update calendar event"
    description = (
        "Update an event of a calendar. Use calendar__list_events first to get "
        "the event. Give the summary, start and end also when they stay the "
        "same. A description, location or rrule that you leave out stays the "
        "same, and an empty string removes the description or location. For a "
        "recurring event without recurrence_id, start and end set the first "
        "occurrence of the whole series: give the times of the first "
        "occurrence, or use recurrence_id with 'THISANDFUTURE' to keep the "
        "earlier occurrences. Not all calendars support this. Only change an "
        "event when the user asks for it."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            **_EVENT_ID_PARAMETERS,
            probatio.Required("summary"): str,
            probatio.Required(
                "start",
                description=(
                    "ISO 8601 date for an all-day event, or date and time. Local "
                    "time is used when no UTC offset is given."
                ),
            ): str,
            probatio.Required(
                "end",
                description=(
                    "The exclusive end, of the same type as start. An all-day "
                    "event ends on the day after its last day."
                ),
            ): str,
            probatio.Optional("description"): str,
            probatio.Optional("location"): str,
            probatio.Optional(
                "rrule",
                description="RFC 5545 recurrence rule, like 'FREQ=WEEKLY;COUNT=3'.",
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Update the event."""
        args = self.parameters(tool_input.tool_args)
        _check_recurrence(args)
        entity = _get_entity(
            hass, args["entity_id"], CalendarEntityFeature.UPDATE_EVENT
        )
        event: dict[str, Any] = {
            EVENT_SUMMARY: args["summary"],
            EVENT_START: _EVENT_TIME(args["start"]),
            EVENT_END: _EVENT_TIME(args["end"]),
        }
        for field in (EVENT_DESCRIPTION, EVENT_LOCATION, EVENT_RRULE):
            if field in args:
                event[field] = args[field]
        event = WEBSOCKET_EVENT_SCHEMA(event)

        try:
            await entity.async_update_event(
                args["uid"],
                event,
                recurrence_id=args.get("recurrence_id"),
                recurrence_range=args.get("recurrence_range"),
            )
        except ValueError as err:
            raise HomeAssistantError(f"Cannot update the event: {err}") from err
        return ToolResult(data={"success": True})


class DeleteEventTool(Tool):
    """LLM Tool to delete an event of a calendar."""

    name = "calendar__delete_event"
    title = "Delete calendar event"
    description = (
        "Delete an event of a calendar. Use calendar__list_events first to get "
        "the 'uid' of the event. Not all calendars support this. A deleted event "
        "cannot be restored, so only delete an event when the user asks for it."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(_EVENT_ID_PARAMETERS)

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete the event."""
        args = self.parameters(tool_input.tool_args)
        _check_recurrence(args)
        entity = _get_entity(
            hass, args["entity_id"], CalendarEntityFeature.DELETE_EVENT
        )
        try:
            await entity.async_delete_event(
                args["uid"],
                recurrence_id=args.get("recurrence_id"),
                recurrence_range=args.get("recurrence_range"),
            )
        except ValueError as err:
            raise HomeAssistantError(f"Cannot delete the event: {err}") from err
        return ToolResult(data={"success": True})


class CalendarGetEventsTool(Tool):
    """LLM Tool allowing querying a calendar."""

    name = "calendar__get_events"
    title = "Get calendar events"
    description = (
        "Get events from a calendar. "
        "When asked if something happens, search the whole week. "
        "Results are RFC 5545 which means 'end' is exclusive."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    def __init__(self, calendars: list[str]) -> None:
        """Init the get events tool."""
        self.parameters = probatio.Schema(
            {
                probatio.Required("calendar"): probatio.In(calendars),
                probatio.Required("range"): probatio.In(["today", "week"]),
            }
        )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Query a calendar."""
        data = self.parameters(tool_input.tool_args)
        result = intent.async_match_targets(
            hass,
            intent.MatchTargetsConstraints(
                name=data["calendar"],
                domains=[DOMAIN],
                assistant=llm_context.assistant,
            ),
        )
        if not result.is_match:
            return ToolResult(data={"error": "Calendar not found"}, error=True)

        entity_id = result.states[0].entity_id
        if data["range"] == "today":
            start = dt_util.now()
            end = dt_util.start_of_local_day() + timedelta(days=1)
        elif data["range"] == "week":
            start = dt_util.now()
            end = dt_util.start_of_local_day() + timedelta(days=7)

        service_data = {
            "entity_id": entity_id,
            "start_date_time": start.isoformat(),
            "end_date_time": end.isoformat(),
        }

        service_result = await hass.services.async_call(
            DOMAIN,
            CalendarService.GET_EVENTS,
            service_data,
            context=llm_context.context,
            blocking=True,
            return_response=True,
        )

        events = [
            event if "T" in event["start"] else {**event, "all_day": True}
            for event in cast(dict, service_result)[entity_id]["events"]
        ]

        return ToolResult(data={"events": events})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the calendar LLM tools for the given API."""
    if api_id == LLM_API_HOME_ASSISTANT:
        return LLMTools(tools=[ListEventsTool(), UpdateEventTool(), DeleteEventTool()])

    if api_id != LLM_API_ASSIST:
        return None

    entity_registry = er.async_get(hass)
    names: list[str] = []
    for state in sorted(hass.states.async_all(DOMAIN), key=attrgetter("name")):
        if not async_should_expose(hass, llm_context.assistant, state.entity_id):
            continue
        entity_entry = entity_registry.async_get(state.entity_id)
        names.extend(intent.async_get_entity_aliases(hass, entity_entry, state=state))

    if not names:
        return None
    return LLMTools(tools=[CalendarGetEventsTool(names)])
