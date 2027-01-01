"""LLM tools for the weather integration."""

from datetime import datetime
from operator import attrgetter
from typing import cast, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er, intent
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import (
    DOMAIN,
    WeatherEntityCapabilityAttribute,
    WeatherEntityFeature,
    WeatherService,
    WeatherServiceArgument,
)

_MAX_FORECASTS = 48
_FORECAST_TYPES = {
    "daily": WeatherEntityFeature.FORECAST_DAILY,
    "hourly": WeatherEntityFeature.FORECAST_HOURLY,
}


def _forecast_types(state: State) -> list[str]:
    """Return the forecast types that a weather entity supports."""
    features = state.attributes.get(ATTR_SUPPORTED_FEATURES, 0)
    return [
        forecast_type
        for forecast_type, feature in _FORECAST_TYPES.items()
        if features & feature
    ]


def _local_time(value: str | datetime) -> str:
    """Return the time of a forecast entry in local time.

    Many weather services use UTC, and models read such a time as local time.
    Some integrations return a datetime instead of a string.
    """
    time = value if isinstance(value, datetime) else dt_util.parse_datetime(value)
    if time is not None and time.tzinfo is not None:
        return dt_util.as_local(time).isoformat()
    return value.isoformat() if isinstance(value, datetime) else value


class WeatherGetForecastTool(Tool):
    """LLM Tool to get the forecast of a weather entity."""

    name = "weather__get_forecast"
    title = "Get weather forecast"
    description = (
        "Get the forecast of a weather entity. Use it for questions about the "
        "weather later today or on the coming days, like 'Will it rain "
        "tomorrow?'. The current weather is in the state of the weather entity. "
        "'daily' has one entry per day and 'hourly' one per hour. Each entry "
        "starts at its 'datetime'. 'units' gives the units of the values. "
        f"Returns at most {_MAX_FORECASTS} entries."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )
    integration = DOMAIN

    def __init__(self, states: list[State], names: list[str]) -> None:
        """Init the get forecast tool."""
        self._entity_ids = [state.entity_id for state in states]
        forecast_types = {
            forecast_type
            for state in states
            for forecast_type in _forecast_types(state)
        }
        self.parameters = probatio.Schema(
            {
                probatio.Required("weather"): probatio.In(names),
                probatio.Required("type"): probatio.In(
                    [
                        forecast_type
                        for forecast_type in _FORECAST_TYPES
                        if forecast_type in forecast_types
                    ]
                ),
            }
        )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Get the forecast."""
        data = self.parameters(tool_input.tool_args)
        states = [
            state
            for entity_id in self._entity_ids
            if (state := hass.states.get(entity_id))
        ]
        # Match only the offered entities, so a weather entity without a
        # forecast and with the same name does not make the name ambiguous.
        # The matcher uses all entities when states is empty.
        if not states:
            return ToolResult(data={"error": "Weather entity not found"}, error=True)
        result = intent.async_match_targets(
            hass,
            intent.MatchTargetsConstraints(
                name=data["weather"],
                domains=[DOMAIN],
                assistant=llm_context.assistant,
            ),
            states=states,
        )
        if not result.is_match:
            return ToolResult(data={"error": "Weather entity not found"}, error=True)

        state = result.states[0]
        # The action raises for an unavailable entity
        if state.state == STATE_UNAVAILABLE:
            return ToolResult(
                data={"error": "Weather entity is unavailable"}, error=True
            )

        if data["type"] not in (forecast_types := _forecast_types(state)):
            return ToolResult(
                data={
                    "error": f"This weather entity has no {data['type']} forecast",
                    "supported_types": list[JsonValueType](forecast_types),
                },
                error=True,
            )

        service_result = await hass.services.async_call(
            DOMAIN,
            WeatherService.GET_FORECASTS,
            {"entity_id": state.entity_id, WeatherServiceArgument.TYPE: data["type"]},
            context=llm_context.context,
            blocking=True,
            return_response=True,
        )
        forecast = cast(dict, service_result)[state.entity_id]["forecast"]
        tool_result: JsonObjectType = {
            "units": {
                attribute.value: unit
                for attribute in WeatherEntityCapabilityAttribute
                if (unit := state.attributes.get(attribute))
            },
            "forecast": [
                {**entry, "datetime": _local_time(entry["datetime"])}
                for entry in forecast[:_MAX_FORECASTS]
            ],
        }
        if len(forecast) > _MAX_FORECASTS:
            tool_result["truncated"] = True
        return ToolResult(data=tool_result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the weather LLM tools when a weather entity with a forecast is exposed."""
    if api_id != LLM_API_ASSIST:
        return None

    entity_registry = er.async_get(hass)
    states: list[State] = []
    names: list[str] = []
    for state in sorted(hass.states.async_all(DOMAIN), key=attrgetter("name")):
        if not _forecast_types(state) or not async_should_expose(
            hass, llm_context.assistant, state.entity_id
        ):
            continue
        entity_entry = entity_registry.async_get(state.entity_id)
        # An entity without names cannot be selected, so it adds no forecast types
        if not (
            aliases := intent.async_get_entity_aliases(hass, entity_entry, state=state)
        ):
            continue
        states.append(state)
        names.extend(aliases)

    if not states:
        return None
    return LLMTools(tools=[WeatherGetForecastTool(states, names)])
