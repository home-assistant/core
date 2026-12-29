"""LLM tools for the logbook integration."""

from datetime import datetime, timedelta
from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.components.recorder import get_instance
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import CONTEXT_USER_ID, DOMAIN, LOGBOOK_ENTRY_ICON, LOGBOOK_ENTRY_WHEN
from .helpers import async_determine_event_types, async_filter_entities
from .processor import EventProcessor

_DEFAULT_TIME_SPAN = timedelta(days=1)
# Without a filter, the logbook has an entry for each change in the home.
_MAX_UNFILTERED_SPAN = timedelta(hours=24)
_MAX_ENTRIES = 200


def _parse_time(value: str) -> datetime | None:
    """Parse a datetime string, assuming local time when no offset is given."""
    try:
        parsed = dt_util.parse_datetime(value, raise_on_error=True)
    except ValueError:
        return None
    return dt_util.as_utc(parsed)


def _error(message: str) -> ToolResult:
    """Return an error result."""
    return ToolResult(data={"error": message}, error=True)


class GetEventsTool(Tool):
    """LLM Tool to get the logbook entries."""

    name = "logbook__get_events"
    title = "Get logbook entries"
    description = (
        "Get the logbook entries for a time span, newest first: the changes of "
        "entities, and the runs of automations and scripts. The context_* fields "
        "tell what caused an entry: context_user is the user, context_name and "
        "context_source the automation or script and its trigger, context_domain "
        "and context_service the action, and context_entity_id and context_state "
        "the change of another entity. The logbook skips counters, images, "
        "proximity entities, and sensors with a unit of measurement, a state "
        "class or a numeric device class. history__get_history gives the "
        "statistics of these sensors, when they are recorded. Without "
        "entity_ids or device_ids, the time span can be at most 24 hours. "
        f"Returns at most {_MAX_ENTRIES} entries. When truncated is set, use the "
        "'when' of the oldest entry as end_time to get older entries."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "entity_ids", description="Only get the entries of these entities."
            ): probatio.All([cv.entity_id], probatio.Length(min=1)),
            probatio.Optional(
                "device_ids",
                description="Only get the entries of these devices and their entities.",
            ): probatio.All([str], probatio.Length(min=1)),
            probatio.Optional(
                "start_time",
                description=(
                    "Start of the time span as an ISO 8601 datetime. Local time is "
                    "used when no UTC offset is given (default: 24 hours before "
                    "end_time)."
                ),
            ): str,
            probatio.Optional(
                "end_time",
                description=(
                    "End of the time span as an ISO 8601 datetime. Local time is "
                    "used when no UTC offset is given (default: now)."
                ),
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the logbook entries."""
        args = self.parameters(tool_input.tool_args)
        now = dt_util.utcnow()

        end_time = _parse_time(args["end_time"]) if "end_time" in args else now
        if end_time is None:
            return _error("Invalid end_time")
        start_time = (
            _parse_time(args["start_time"])
            if "start_time" in args
            else end_time - _DEFAULT_TIME_SPAN
        )
        if start_time is None:
            return _error("Invalid start_time")
        if start_time >= end_time:
            return _error("start_time must be before end_time")

        entity_ids: list[str] | None = args.get("entity_ids")
        device_ids: list[str] | None = args.get("device_ids")
        if not entity_ids and not device_ids:
            if end_time - start_time > _MAX_UNFILTERED_SPAN:
                return _error(
                    "The time span is too long without entity_ids or device_ids. "
                    "Use a shorter time span or filter on entities or devices."
                )
        if device_ids:
            # The device filter only matches events that name the device, not
            # the state changes of its entities.
            ent_reg = er.async_get(hass)
            entity_ids = list(entity_ids or ())
            entity_ids.extend(
                entry.entity_id
                for device_id in device_ids
                # A disabled entity keeps its recorded changes
                for entry in er.async_entries_for_device(
                    ent_reg, device_id, include_disabled_entities=True
                )
                if entry.entity_id not in entity_ids
            )
        if entity_ids and not (entity_ids := async_filter_entities(hass, entity_ids)):
            if not device_ids:
                return _error(
                    "The logbook does not record the changes of these entities. It "
                    "skips counters, images, proximity entities, and sensors with a "
                    "unit of measurement, a state class or a numeric device class. "
                    "history__get_history gives the statistics of these sensors, "
                    "when they are recorded."
                )
        entity_ids = entity_ids or None

        if start_time > now:
            return ToolResult(data={"entries": []})

        event_processor = EventProcessor(
            hass,
            async_determine_event_types(hass, entity_ids, device_ids),
            entity_ids,
            device_ids,
            timestamp=True,
        )
        events = await get_instance(hass).async_add_executor_job(
            event_processor.get_events, start_time, end_time
        )
        total = len(events)

        events = events[-_MAX_ENTRIES:]
        user_names: dict[str, str] = {}
        user_ids: set[str] = {
            user_id for event in events if (user_id := event.get(CONTEXT_USER_ID))
        }
        for user_id in user_ids:
            if (user := await hass.auth.async_get_user(user_id)) and user.name:
                user_names[user_id] = user.name

        result: JsonObjectType = {
            "entries": list[JsonValueType](
                _format_entry(event, user_names) for event in reversed(events)
            )
        }
        if total > _MAX_ENTRIES:
            result["truncated"] = True
            result["total"] = total
        return ToolResult(data=result)


def _format_entry(event: dict[str, Any], user_names: dict[str, str]) -> JsonObjectType:
    """Format a logbook entry for LLM consumption."""
    entry: JsonObjectType = {
        "when": dt_util.as_local(
            dt_util.utc_from_timestamp(event[LOGBOOK_ENTRY_WHEN])
        ).isoformat()
    }
    for key, value in event.items():
        if key in (LOGBOOK_ENTRY_WHEN, LOGBOOK_ENTRY_ICON) or value is None:
            continue
        if key == CONTEXT_USER_ID:
            entry["context_user"] = user_names.get(value, value)
        else:
            entry[key] = value
    return entry


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the logbook LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetEventsTool()])
