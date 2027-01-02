"""LLM tools for the homeassistant integration."""

from collections.abc import Iterator, Mapping
from decimal import Decimal
from enum import Enum
from operator import attrgetter
from typing import Any, override

import probatio

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.llm import LLMTools
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    async_rounded_state,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant, State, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    intent,
    translation,
)
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    rank_name_match,
    substitute_translation_placeholders,
)
from homeassistant.helpers.service import (
    async_get_all_descriptions,
    async_prepare_call_from_config,
)
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util, yaml as yaml_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DATA_EXPOSED_ENTITIES, DOMAIN
from .exposed_entities import KNOWN_ASSISTANTS, async_expose_entity, async_should_expose

# Domains bucketed out of the exposed-entity overview.
CALENDAR_DOMAIN = "calendar"
SCRIPT_DOMAIN = "script"

TEMPLATE_RENDER_TIMEOUT = 3
TEMPLATE_MAX_OUTPUT = 16 * 1024

ACTION_SEARCH_LIMIT = 3
ACTION_DESCRIPTION_MAX_SIZE = 16 * 1024

NO_ENTITIES_PROMPT = (
    "Only if the user wants to control a device, tell them to expose entities "
    "to their voice assistant in Home Assistant."
)

DYNAMIC_CONTEXT_PROMPT = (
    "You ARE equipped to answer questions about the"
    " current state of\n"
    "the home by retrieving live context."
    " This is a primary function."
    " Do not state you lack the\n"
    "functionality if the question requires live data.\n"
    "If the user asks about device existence/type"
    ' (e.g., "Do I have lights in the bedroom?"):'
    " Answer\n"
    "from the static context below.\n"
    "If the user asks about the CURRENT state, value,"
    ' or mode (e.g., "Is the lock locked?",\n'
    '"Is the fan on?",'
    ' "What mode is the thermostat in?",'
    ' "What is the temperature outside?"):\n'
    "    1.  Recognize this requires live data.\n"
    "    2.  You MUST use the provided tool to retrieve live context."
    " This tool will provide the needed real-time"
    " information (like temperature from the local"
    " weather, lock status, etc.).\n"
    "    3.  Use the tool's response to answer the"
    " user accurately, stating the actual value or"
    " state it returned.\n"
    "    4.  You MUST call the live context tool again for every new"
    " question about current state. This includes repeated questions"
    " and questions about devices already listed in an earlier result."
    " The data from previous turns could be outdated.\n"
    "For general knowledge questions not about the"
    " home: Answer truthfully from internal"
    " knowledge.\n"
)


@callback
def async_get_exposed_entities(
    hass: HomeAssistant,
    assistant: str,
    include_state: bool = True,
) -> dict[str, dict[str, Any]]:
    """Get exposed entities, ignoring calendars and scripts."""
    area_registry = ar.async_get(hass)
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    floor_registry = fr.async_get(hass)
    interesting_attributes = {
        "temperature",
        "current_temperature",
        "temperature_unit",
        "brightness",
        "color_temp_kelvin",
        "humidity",
        "unit_of_measurement",
        "device_class",
        "current_position",
        "percentage",
        "fan_mode",
        "fan_modes",
        "volume_level",
        "media_title",
        "media_artist",
        "media_album_name",
    }

    entities: dict[str, dict[str, Any]] = {}

    for state in sorted(hass.states.async_all(), key=attrgetter("name")):
        if not async_should_expose(hass, assistant, state.entity_id):
            continue

        # Calendars and scripts have their own tools; skip them here.
        if state.domain in (CALENDAR_DOMAIN, SCRIPT_DOMAIN):
            continue

        entity_entry = entity_registry.async_get(state.entity_id)
        device_entry = (
            device_registry.async_get(entity_entry.device_id)
            if entity_entry is not None and entity_entry.device_id is not None
            else None
        )
        names = intent.async_get_entity_aliases(hass, entity_entry, state=state)
        area_names = []
        floor_names = []

        area_entry: ar.AreaEntry | None = None
        if entity_entry is not None:
            if (
                entity_entry.area_id is not None
                and (
                    entity_entry_area := area_registry.async_get_area(
                        entity_entry.area_id
                    )
                )
                is not None
            ):
                # Entity is in area
                area_entry = entity_entry_area
            elif device_entry is not None:
                # Check the device's effective area
                if (
                    device_area_id := dr.async_get_effective_area_id(hass, device_entry)
                ) is not None and (
                    device_area := area_registry.async_get_area(device_area_id)
                ) is not None:
                    area_entry = device_area

        if area_entry is not None:
            area_names.append(area_entry.name)
            area_names.extend(sorted(area_entry.aliases))
            if (
                area_entry.floor_id is not None
                and (floor_entry := floor_registry.async_get_floor(area_entry.floor_id))
                is not None
            ):
                floor_names.append(floor_entry.name)
                floor_names.extend(sorted(floor_entry.aliases))

        info: dict[str, Any] = {
            "names": ", ".join(names),
            "domain": state.domain,
        }

        if include_state:
            info["state"] = state.state

            # Format numeric states with configured display precision
            if state.domain == SENSOR_DOMAIN:
                info["state"] = async_rounded_state(hass, state.entity_id, state)

            # Convert timestamp device_class states from UTC to local time
            if (
                state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
                == SensorDeviceClass.TIMESTAMP
                and state.state
            ):
                if (parsed_utc := dt_util.parse_datetime(state.state)) is not None:
                    info["state"] = dt_util.as_local(parsed_utc).isoformat()

        if area_names:
            info["areas"] = ", ".join(area_names)

        if floor_names:
            info["floors"] = ", ".join(floor_names)

        if include_state and (
            attributes := {
                str(attr_name): (
                    str(attr_value)
                    if isinstance(attr_value, (Enum, Decimal, int))
                    else [str(item) for item in attr_value]
                    if isinstance(attr_value, (list, tuple))
                    else attr_value
                )
                for attr_name, attr_value in state.attributes.items()
                if attr_name in interesting_attributes
            }
        ):
            # Tools take brightness as a 0-100 percentage; the attribute is 0-255.
            if state.domain == LIGHT_DOMAIN and isinstance(
                brightness := state.attributes.get("brightness"), int
            ):
                pct = round(brightness / 255 * 100)
                attributes["brightness_pct"] = str(
                    max(pct, 1) if brightness > 0 else pct
                )
            info["attributes"] = attributes

        entities[state.entity_id] = info

    return entities


def _search_name_matches(
    hass: HomeAssistant, name_filter: str, states: list[State]
) -> list[State]:
    """Return the states whose name, alias or entity ID contains the filter."""
    if not (query := name_filter.strip().casefold()):
        return []
    entity_registry = er.async_get(hass)
    found = []
    for state in states:
        entry = entity_registry.async_get(state.entity_id)
        aliases = er.async_get_entity_aliases(hass, entry) if entry else ()
        if (
            rank_name_match(query, (state.name,), aliases, (state.entity_id,))
            is not None
        ):
            found.append(state)
    return found


def _live_context_match_error(
    match_result: intent.MatchTargetsResult,
    name_filter: str | None,
    area_filter: str | None,
    domain_filter: list[str] | None,
) -> str:
    """Build an actionable error message for a failed GetLiveContext match."""
    reason = match_result.no_match_reason
    if reason is intent.MatchFailedReason.INVALID_AREA:
        return f"Area '{match_result.no_match_name}' does not exist"
    if reason is intent.MatchFailedReason.NAME:
        return f"No exposed entities matched name '{name_filter}'"
    if reason is intent.MatchFailedReason.AREA:
        return f"No exposed entities found in area '{area_filter}'"
    if reason is intent.MatchFailedReason.DOMAIN:
        domains = ", ".join(domain_filter) if domain_filter else ""
        return f"No exposed entities found in domain(s): {domains}"
    return "No entities matched the provided filter"


class GetLiveContextTool(Tool):
    """Tool for getting the current state of exposed entities.

    This returns state for all entities that have been exposed to
    the assistant. This is different than the GetState intent, which
    returns state for entities based on intent parameters.
    """

    name = "homeassistant__GetLiveContext"
    title = "Get live context"
    description = (
        "Provides real-time information about the"
        " CURRENT state, value, or mode of devices,"
        " sensors, entities, or areas. "
        "Use this tool for: "
        "1. Answering questions about current"
        " conditions (e.g., 'Is the light on?'). "
        "2. As the first step in conditional actions"
        " (e.g., 'If the weather is rainy, turn off"
        " sprinklers' requires checking the weather"
        " first). "
        "You may filter for devices by name, domain,"
        " and area, including combining those"
        " filters. "
        "Prefer filtering by domain when searching"
        " for multiple devices of the same type."
    )
    annotations = ToolAnnotations(read_only=True, open_world=False)
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "name",
                description=(
                    "Filter entities by name or alias (case-insensitive)."
                    " Without an exact match, returns the entities whose name,"
                    " alias or entity ID contains it."
                ),
            ): cv.string,
            probatio.Optional(
                "domain",
                description=(
                    "Filter entities by domain"
                    " (e.g. 'light', 'sensor')."
                    " Accepts a single domain or a list."
                ),
            ): probatio.Any(cv.string, [cv.string]),
            probatio.Optional(
                "area",
                description="Filter entities by area name or alias (case-insensitive).",
            ): cv.string,
        }
    )

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        """Get the current state of exposed entities."""
        args = self.parameters(tool_input.tool_args)
        exposed_entities = async_get_exposed_entities(hass, llm_context.assistant)

        if not exposed_entities:
            return ToolResult(data={"error": NO_ENTITIES_PROMPT}, error=True)

        name_filter = args.get("name")
        area_filter = args.get("area")
        domain_filter = args.get("domain")

        if isinstance(domain_filter, str):
            domain_filter = [domain_filter]

        if domain_filter is not None:
            domain_filter = [
                normalized_domain
                for domain in domain_filter
                if (normalized_domain := domain.strip().lower())
            ]

        if name_filter or area_filter or domain_filter:
            exposed_states = [
                state
                for entity_id in exposed_entities
                if (state := hass.states.get(entity_id)) is not None
            ]
            match_result = intent.async_match_targets(
                hass,
                intent.MatchTargetsConstraints(
                    name=name_filter,
                    area_name=area_filter,
                    domains=domain_filter,
                    # This tool only returns context, so multiple entities
                    # sharing a name (e.g. "AC" in two areas) should all be
                    # returned rather than failing as an ambiguous match.
                    allow_duplicate_names=True,
                ),
                states=exposed_states,
            )

            if name_filter and match_result.no_match_reason in (
                intent.MatchFailedReason.NAME,
                intent.MatchFailedReason.AREA,
                intent.MatchFailedReason.DOMAIN,
            ):
                # No exact name match, or only outside the area or domain
                # filters: fall back to the entities whose names contain the
                # filter. Only the entities the other filters allow are
                # searched, and without a hit the original error is kept.
                candidates = exposed_states
                if area_filter or domain_filter:
                    candidates = intent.async_match_targets(
                        hass,
                        intent.MatchTargetsConstraints(
                            area_name=area_filter,
                            domains=domain_filter,
                        ),
                        states=exposed_states,
                    ).states
                if found := _search_name_matches(hass, name_filter, candidates):
                    match_result = intent.MatchTargetsResult(
                        is_match=True, states=found
                    )

            if not match_result.is_match:
                return ToolResult(
                    data={
                        "error": _live_context_match_error(
                            match_result, name_filter, area_filter, domain_filter
                        )
                    },
                    error=True,
                )

            matched_ids = {state.entity_id for state in match_result.states}
            entities = [
                info
                for entity_id, info in exposed_entities.items()
                if entity_id in matched_ids
            ]
        else:
            entities = list(exposed_entities.values())

        prompt = [
            "Live Context: An overview of the areas"
            " and the devices in this smart home:",
            yaml_util.dump(entities),
        ]
        return ToolResult(data={"result": "\n".join(prompt)})


class RenderTemplateTool(Tool):
    """Tool for rendering a template."""

    name = "homeassistant__render_template"
    title = "Render template"
    description = (
        "Render a Home Assistant Jinja2 template and return the output as a string. "
        "Templates can read the state and attributes of all entities and use "
        "Home Assistant template functions, for example for areas, devices, "
        "labels, and time."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "template", description="The Jinja2 template to render."
            ): cv.string,
            probatio.Optional(
                "variables",
                description=(
                    "Variables available to the template, for example sample "
                    "trigger data: {'trigger': {'to_state': {'state': 'on'}}}."
                ),
            ): dict,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Render the template."""
        args = self.parameters(tool_input.tool_args)
        variables = args.get("variables")
        template = Template(args["template"], hass)
        try:
            # Renders in a thread first, so a slow template cannot block the event loop.
            if await template.async_render_will_timeout(
                TEMPLATE_RENDER_TIMEOUT, variables, strict=True
            ):
                return ToolResult(
                    data={
                        "error": "Template rendering exceeded the maximum time of "
                        f"{TEMPLATE_RENDER_TIMEOUT} seconds"
                    },
                    error=True,
                )
            result = template.async_render(variables, parse_result=False, strict=True)
        except TemplateError as err:
            return ToolResult(data={"error": str(err)}, error=True)
        if len(result) > TEMPLATE_MAX_OUTPUT:
            return ToolResult(
                data={
                    "error": f"Template output of {len(result)} characters exceeded "
                    f"the maximum of {TEMPLATE_MAX_OUTPUT} characters"
                },
                error=True,
            )
        return ToolResult(data={"result": result})


def _action_fields(fields: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield the fields of an action, including the fields inside sections."""
    for field, config in fields.items():
        if "fields" in config:
            yield from config["fields"].items()
        else:
            yield field, config


def _describe_action(
    action_id: str, action_description: dict[str, Any], translations: dict[str, str]
) -> dict[str, Any]:
    """Return the name, description, target and fields of an action."""
    domain, action = action_id.split(".", 1)
    key = f"component.{domain}.services.{action}"
    placeholders = action_description.get("description_placeholders", {})

    def text(config: dict[str, Any], item: str, translation_key: str) -> str:
        """Return a text of the description, else its translation."""
        value = config.get(item) or translations.get(translation_key, "")
        return substitute_translation_placeholders(value, placeholders) or ""

    fields: dict[str, dict[str, Any]] = {}
    for field, config in _action_fields(action_description["fields"]):
        field_info: dict[str, Any] = {}
        if description := text(
            config, "description", f"{key}.fields.{field}.description"
        ):
            field_info["description"] = description
        if config.get("required"):
            field_info["required"] = True
        if "selector" in config:
            field_info["selector"] = config["selector"]
        fields[field] = field_info

    result: dict[str, Any] = {
        "action": action_id,
        "name": text(action_description, "name", f"{key}.name"),
        "description": text(action_description, "description", f"{key}.description"),
        "fields": fields,
    }
    if "target" in action_description:
        # An empty target accepts any entity, device, area, floor or label
        result["target"] = action_description["target"] or {}
    return result


class SearchActionsTool(Tool):
    """Tool for searching the actions that Home Assistant can perform."""

    name = "homeassistant__search_actions"
    title = "Search actions"
    description = (
        "Search the actions that Home Assistant can perform. Each word of the query "
        "must appear in the action ID, name or description. An exact action ID or "
        "name ranks first. Returns the "
        f"{ACTION_SEARCH_LIMIT} best matches with their target and fields."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "query",
                description="Words to find, case-insensitive, e.g. 'light turn on'.",
            ): probatio.All(str, probatio.NonEmpty()),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Search the actions."""
        args = self.parameters(tool_input.tool_args)
        query = args["query"].strip().casefold()
        words = query.replace("_", " ").split()
        descriptions = await async_get_all_descriptions(hass)
        translations = await translation.async_get_translations(
            hass, "en", "services", descriptions
        )

        matches: list[tuple[int, str, dict[str, Any]]] = []
        for domain, domain_actions in descriptions.items():
            for action, action_description in domain_actions.items():
                found = _describe_action(
                    f"{domain}.{action}", action_description, translations
                )
                head = f"{found['action']} {found['name']}".replace("_", " ").casefold()
                text = f"{head} {found['description'].casefold()}"
                if not all(word in text for word in words):
                    continue
                # Exact matches first, then matches on ID and name, then description
                if query in (found["action"], found["name"].casefold()):
                    rank = 0
                elif all(word in head for word in words):
                    rank = 1
                else:
                    rank = 2
                matches.append((rank, found["action"], found))
        matches.sort(key=lambda match: match[:2])

        actions = [found for _, _, found in matches[:ACTION_SEARCH_LIMIT]]
        for found in actions:
            # Some actions list so many select options that they would fill the context
            if len(json_dumps(found)) > ACTION_DESCRIPTION_MAX_SIZE:
                for field_info in found["fields"].values():
                    field_info.pop("selector", None)
                found["note"] = (
                    "The selectors of the fields are left out to save space."
                )
        result: dict[str, Any] = {"actions": actions}
        if len(matches) > ACTION_SEARCH_LIMIT:
            result["more"] = (
                f"{len(matches)} actions match. Use a more specific query to "
                "find the others."
            )
        return ToolResult(data=result)


def _templates(value: Any) -> Iterator[Template]:
    """Yield the templates in a complex template."""
    if isinstance(value, Template):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _templates(item)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _templates(key)
            yield from _templates(item)


class CallActionTool(Tool):
    """Tool for calling an action."""

    name = "homeassistant__call_action"
    title = "Call action"
    description = (
        "Call a Home Assistant action and return its response, if the action has "
        "one. Values in target and data can be templates, as in a script."
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "action", description="The action to call, e.g. 'light.turn_on'."
            ): cv.service,
            probatio.Optional(
                "target",
                description=(
                    "What the action acts on, with the keys entity_id, device_id, "
                    "area_id, floor_id and label_id."
                ),
            ): dict,
            probatio.Optional("data", description="The fields of the action."): dict,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Call the action."""
        args = self.parameters(tool_input.tool_args)
        domain, action = args["action"].split(".", 1)
        try:
            config = cv.SERVICE_SCHEMA(args)
        except probatio.Invalid as err:
            return ToolResult(data={"error": str(err)}, error=True)
        for template in _templates(config):
            # Renders in a thread first, so a slow template cannot block the event loop.
            try:
                will_timeout = await template.async_render_will_timeout(
                    TEMPLATE_RENDER_TIMEOUT, strict=True
                )
            except TemplateError as err:
                return ToolResult(data={"error": str(err)}, error=True)
            if will_timeout:
                return ToolResult(
                    data={
                        "error": "Template rendering exceeded the maximum time of "
                        f"{TEMPLATE_RENDER_TIMEOUT} seconds"
                    },
                    error=True,
                )
        # Checked after rendering, which awaits, so a reload cannot remove the action
        if not hass.services.has_service(domain, action):
            return ToolResult(
                data={"error": f"Action {args['action']} does not exist."},
                error=True,
            )
        return_response = (
            hass.services.supports_response(domain, action) is not SupportsResponse.NONE
        )
        try:
            params = async_prepare_call_from_config(hass, config)
        # A template that renders to a list or dict cannot be a key in the data
        except (HomeAssistantError, TypeError) as err:
            return ToolResult(data={"error": str(err)}, error=True)
        try:
            response = await hass.services.async_call(
                **params,
                blocking=True,
                context=llm_context.context,
                return_response=return_response,
            )
        except (HomeAssistantError, probatio.Invalid) as err:
            return ToolResult(data={"error": str(err)}, error=True)
        if return_response:
            return ToolResult(data={"response": response})
        return ToolResult(data={"success": True})


def _unknown_entities_error(
    hass: HomeAssistant, entity_ids: list[str]
) -> ToolResult | None:
    """Return an error when an entity is not known to Home Assistant."""
    entity_registry = er.async_get(hass)
    legacy_entities = hass.data[DATA_EXPOSED_ENTITIES].entities
    if unknown := [
        entity_id
        for entity_id in entity_ids
        if entity_registry.async_get(entity_id) is None
        and hass.states.get(entity_id) is None
        and entity_id not in legacy_entities
    ]:
        return ToolResult(
            data={"error": f"Entities not found: {', '.join(unknown)}"}, error=True
        )
    return None


class GetExposedEntitiesTool(Tool):
    """Tool for getting the entities that are exposed to the assistants."""

    name = "homeassistant__get_exposed_entities"
    title = "Get exposed entities"
    description = (
        "Get the entities that are exposed to the voice assistants. An assistant "
        "can only see and control the entities that are exposed to it. "
        "'conversation' is Assist. 'cloud.alexa' and 'cloud.google_assistant' are "
        "Alexa and Google Assistant through Home Assistant Link. Returns the "
        "exposed entity IDs of each assistant, and 'expose_new', which tells if "
        "Home Assistant exposes new entities of common types to that assistant. "
        "The result uses each entity's stored exposure setting, or the default "
        "if no setting is stored. An assistant cannot use a disabled entity."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "assistants", description="Only get these assistants (default: all)."
            ): probatio.All([probatio.In(KNOWN_ASSISTANTS)], probatio.Length(min=1)),
            probatio.Optional(
                "entity_ids",
                description=(
                    "Only check these entities. An entity that is not in the "
                    "result is not exposed."
                ),
            ): probatio.All([cv.entity_id], probatio.Length(min=1)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the exposed entities of the assistants."""
        args = self.parameters(tool_input.tool_args)
        exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
        entity_ids: set[str]
        if "entity_ids" in args:
            if error := _unknown_entities_error(hass, args["entity_ids"]):
                return error
            entity_ids = set(args["entity_ids"])
        else:
            entity_ids = {
                *er.async_get(hass).entities,
                *exposed_entities.entities,
                *hass.states.async_entity_ids(),
            }

        assistants: JsonObjectType = {
            assistant: {
                "expose_new": exposed_entities.async_get_expose_new_entities(assistant),
                "entity_ids": list[JsonValueType](
                    sorted(
                        entity_id
                        for entity_id in entity_ids
                        if exposed_entities.async_get_should_expose(
                            assistant, entity_id
                        )
                    )
                ),
            }
            for assistant in args.get("assistants", KNOWN_ASSISTANTS)
        }
        return ToolResult(data={"assistants": assistants})


class ExposeEntitiesTool(Tool):
    """Tool for exposing entities to the assistants."""

    name = "homeassistant__expose_entities"
    title = "Expose entities"
    description = (
        "Expose entities to voice assistants, or stop exposing them. An assistant "
        "can see and control the entities that are exposed to it, so only change "
        "this when the user asks for it. Do not expose locks, alarms, garage doors "
        "or other security devices unless the user names them. 'conversation' is "
        "Assist. 'cloud.alexa' and 'cloud.google_assistant' are Alexa and Google "
        "Assistant through Home Assistant Link. Returns the entity IDs that "
        "changed."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required("entity_ids"): probatio.All(
                [cv.entity_id], probatio.Length(min=1)
            ),
            probatio.Required("assistants"): probatio.All(
                [probatio.In(KNOWN_ASSISTANTS)], probatio.Length(min=1)
            ),
            probatio.Required(
                "should_expose",
                description="True to expose the entities, false to stop exposing them.",
            ): bool,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Expose the entities to the assistants, or stop exposing them."""
        args = self.parameters(tool_input.tool_args)
        entity_ids: list[str] = args["entity_ids"]
        should_expose: bool = args["should_expose"]
        if error := _unknown_entities_error(hass, entity_ids):
            return error

        exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
        changed_entity_ids: set[str] = set()
        for entity_id in entity_ids:
            for assistant in args["assistants"]:
                if (
                    exposed_entities.async_get_should_expose(assistant, entity_id)
                    != should_expose
                ):
                    changed_entity_ids.add(entity_id)
                async_expose_entity(hass, assistant, entity_id, should_expose)
        return ToolResult(
            data={"changed_entity_ids": list[JsonValueType](sorted(changed_entity_ids))}
        )


class SetExposeNewEntitiesTool(Tool):
    """Tool for setting if the assistants expose new entities."""

    name = "homeassistant__set_expose_new_entities"
    title = "Set expose new entities"
    description = (
        "Set if Home Assistant exposes new entities of common types, like lights "
        "and switches, to voice assistants. This also changes the existing "
        "entities without a stored exposure setting, not only new entities, so "
        "only change it when the user asks for it. Use "
        "homeassistant__get_exposed_entities before and after to see what "
        "changes. 'conversation' is Assist. 'cloud.alexa' and "
        "'cloud.google_assistant' are Alexa and Google Assistant through Home "
        "Assistant Link. Returns the assistants that changed."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required("assistants"): probatio.All(
                [probatio.In(KNOWN_ASSISTANTS)], probatio.Length(min=1)
            ),
            probatio.Required(
                "expose_new",
                description=(
                    "True to expose new entities, false to stop exposing them."
                ),
            ): bool,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Set if the assistants expose new entities."""
        args = self.parameters(tool_input.tool_args)
        expose_new: bool = args["expose_new"]
        exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
        changed_assistants: set[str] = set()
        for assistant in args["assistants"]:
            if exposed_entities.async_get_expose_new_entities(assistant) != expose_new:
                changed_assistants.add(assistant)
                exposed_entities.async_set_expose_new_entities(assistant, expose_new)
        return ToolResult(
            data={"changed_assistants": list[JsonValueType](sorted(changed_assistants))}
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the homeassistant LLM tools for the given API."""
    if api_id == LLM_API_HOME_ASSISTANT:
        return LLMTools(
            tools=[
                RenderTemplateTool(),
                SearchActionsTool(),
                CallActionTool(),
                GetExposedEntitiesTool(),
                ExposeEntitiesTool(),
                SetExposeNewEntitiesTool(),
            ]
        )

    if api_id != LLM_API_ASSIST:
        return None

    exposed_entities = async_get_exposed_entities(
        hass, llm_context.assistant, include_state=False
    )
    if exposed_entities:
        prompt = "\n".join(
            [
                DYNAMIC_CONTEXT_PROMPT,
                "Static Context: An overview of the areas"
                " and the devices in this smart home:",
                yaml_util.dump(list(exposed_entities.values())),
            ]
        )
    else:
        prompt = NO_ENTITIES_PROMPT

    return LLMTools(tools=[GetLiveContextTool()], prompt=prompt)
