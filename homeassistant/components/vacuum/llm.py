"""LLM tools for the vacuum integration."""

from collections.abc import Mapping
from dataclasses import asdict
from typing import Any, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    entity_registry as er,
    intent,
)
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLM_API_HOME_ASSISTANT,
    IntentTool,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DATA_COMPONENT, DOMAIN, VacuumEntityFeature
from .entity import StateVacuumEntity
from .intent import (
    INTENT_VACUUM_CLEAN_AREA,
    INTENT_VACUUM_RETURN_TO_BASE,
    INTENT_VACUUM_START,
)

_NON_EMPTY_STRING = probatio.All(str, probatio.Strip, probatio.NonEmpty())
_ENTITY_ID = probatio.Required("entity_id", description="The entity ID of the vacuum.")

# Each intent dispatches a command to the user's own vacuum, and the command
# runs again on every call.
LLM_ANNOTATIONS = ToolAnnotations(open_world=False)

# Intents owned by this integration that are exposed as LLM tools.
LLM_INTENTS = {
    INTENT_VACUUM_CLEAN_AREA: "Clean area",
    INTENT_VACUUM_RETURN_TO_BASE: "Return vacuum to base",
    INTENT_VACUUM_START: "Start vacuum",
}


def _get_entity(hass: HomeAssistant, entity_id: str) -> StateVacuumEntity:
    """Return a vacuum entity that can clean areas."""
    if (entity := hass.data[DATA_COMPONENT].get_entity(entity_id)) is None:
        raise HomeAssistantError(f"Vacuum '{entity_id}' not found.")
    if (
        VacuumEntityFeature.CLEAN_AREA not in entity.supported_features
        or entity.registry_entry is None
    ):
        raise HomeAssistantError(f"Vacuum '{entity_id}' cannot clean areas.")
    return entity


def _get_options(entity: StateVacuumEntity) -> Mapping[str, Any]:
    """Return the vacuum options of the entity."""
    # The vacuum can be removed while its segments are fetched
    if entity.registry_entry is None:
        raise HomeAssistantError(f"Vacuum '{entity.entity_id}' not found.")
    return entity.registry_entry.options.get(DOMAIN, {})


def _format_areas(area_mapping: dict[str, list[str]]) -> list[JsonValueType]:
    """Format the area mapping of a vacuum for LLM consumption."""
    return [
        {"area_id": area_id, "segment_ids": list[JsonValueType](segment_ids)}
        for area_id, segment_ids in area_mapping.items()
    ]


class GetSegmentsTool(Tool):
    """LLM Tool to get the segments and the area mapping of a vacuum."""

    name = "vacuum__get_segments"
    title = "Get vacuum segments"
    description = (
        "Get the segments (rooms) that a vacuum can clean, and the areas that "
        "are mapped to them. A vacuum can only clean an area that is mapped to "
        "one or more of its segments. 'areas' is missing when no mapping is set. "
        "'segments_changed' means that the vacuum has other segments than at the "
        "time of the mapping, so the mapping needs a check. Use "
        "vacuum__set_area_mapping to set the mapping."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema({_ENTITY_ID: cv.entity_id})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the segments and the area mapping of the vacuum."""
        entity_id: str = self.parameters(tool_input.tool_args)["entity_id"]
        entity = _get_entity(hass, entity_id)
        segments = await entity.async_get_segments()
        result: JsonObjectType = {
            "entity_id": entity_id,
            "segments": [
                {
                    key: value
                    for key, value in asdict(segment).items()
                    if value is not None
                }
                for segment in segments
            ],
        }
        # Read the options after the fetch, which can take long
        if (area_mapping := _get_options(entity).get("area_mapping")) is not None:
            result["areas"] = _format_areas(area_mapping)
            # The order of the segments can change between fetches
            result["segments_changed"] = {
                segment.id: segment for segment in entity.last_seen_segments or []
            } != {segment.id: segment for segment in segments}
        return ToolResult(data=result)


class SetAreaMappingTool(Tool):
    """LLM Tool to map areas to the segments of a vacuum."""

    name = "vacuum__set_area_mapping"
    title = "Set vacuum area mapping"
    description = (
        "Set which segments (rooms) of a vacuum belong to which Home Assistant "
        "areas, so that the vacuum can clean an area. This replaces the whole "
        "mapping of the vacuum, so also give the areas that stay the same. Use "
        "vacuum__get_segments first for the segment IDs and the current mapping, "
        "and search__search for the area IDs. An area can have more than one "
        "segment."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            _ENTITY_ID: cv.entity_id,
            probatio.Required("areas"): [
                {
                    probatio.Required("area_id"): _NON_EMPTY_STRING,
                    probatio.Required("segment_ids"): probatio.All(
                        [str], probatio.Length(min=1)
                    ),
                }
            ],
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Set the area mapping of the vacuum."""
        args = self.parameters(tool_input.tool_args)
        entity_id: str = args["entity_id"]
        entity = _get_entity(hass, entity_id)
        area_mapping: dict[str, list[str]] = {
            area["area_id"]: area["segment_ids"] for area in args["areas"]
        }
        if len(area_mapping) != len(args["areas"]):
            raise HomeAssistantError("An area is listed more than once.")
        area_registry = ar.async_get(hass)
        if unknown_areas := [
            area_id
            for area_id in area_mapping
            if area_registry.async_get_area(area_id) is None
        ]:
            raise HomeAssistantError(f"Areas not found: {', '.join(unknown_areas)}")

        segments = await entity.async_get_segments()
        options = _get_options(entity)
        # The stored mapping can hold segments of a map that is not active now
        segment_ids = {segment.id for segment in segments}.union(
            *options.get("area_mapping", {}).values()
        )
        if unknown_segments := sorted(
            {
                segment_id
                for area_segments in area_mapping.values()
                for segment_id in area_segments
            }
            - segment_ids
        ):
            raise HomeAssistantError(
                f"Segments not found: {', '.join(unknown_segments)}"
            )

        er.async_get(hass).async_update_entity_options(
            entity_id,
            DOMAIN,
            {
                **options,
                "area_mapping": area_mapping,
                "last_seen_segments": [asdict(segment) for segment in segments],
            },
        )
        return ToolResult(
            data={"entity_id": entity_id, "areas": _format_areas(area_mapping)}
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the vacuum LLM tools for the given API."""
    if api_id == LLM_API_HOME_ASSISTANT:
        return LLMTools(tools=[GetSegmentsTool(), SetAreaMappingTool()])

    if api_id != LLM_API_ASSIST:
        return None

    if not llm_context.assistant:
        return None

    if not any(
        async_should_expose(hass, llm_context.assistant, state.entity_id)
        for state in hass.states.async_all(DOMAIN)
    ):
        return None

    tools: list[Tool] = [
        IntentTool(
            f"{DOMAIN}__{handler.intent_type}",
            handler,
            title=LLM_INTENTS[handler.intent_type],
            integration=DOMAIN,
            annotations=LLM_ANNOTATIONS,
        )
        for handler in intent.async_get(hass)
        if handler.intent_type in LLM_INTENTS
    ]
    return LLMTools(tools=tools)
