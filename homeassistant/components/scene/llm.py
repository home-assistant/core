"""LLM tools for the scene integration."""

import asyncio
from typing import Any, override

import probatio

from homeassistant.components.homeassistant.scene import HomeAssistantScene
from homeassistant.components.llm import LLMTools
from homeassistant.const import CONF_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    category_registry as cr,
    config_validation as cv,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.config_editor import config_hash
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType, json_loads_object
from homeassistant.util.uuid import random_uuid_hex

from .config import async_get_config_editor
from .const import DATA_COMPONENT, DOMAIN

_LIMIT = 50
_RELOAD_TIMEOUT = 5


class ListScenesTool(Tool):
    """LLM Tool to list the scenes."""

    name = "scene__list_scenes"
    title = "List scenes"
    description = (
        "List the scenes, sorted by name, with when they were last activated, "
        "their area, category and labels. "
        f"Returns at most {_LIMIT} scenes per call."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "offset",
                description=(
                    "Number of scenes to skip. Use the next_offset of the previous "
                    "result."
                ),
                default=0,
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=0)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return a page of the scenes."""
        offset: int = self.parameters(tool_input.tool_args)["offset"]
        states = sorted(
            hass.states.async_all(DOMAIN),
            key=lambda state: (state.name.casefold(), state.entity_id),
        )

        ent_reg = er.async_get(hass)
        area_reg = ar.async_get(hass)
        cat_reg = cr.async_get(hass)
        lab_reg = lr.async_get(hass)

        scenes: list[JsonValueType] = []
        for state in states[offset : offset + _LIMIT]:
            # The state of a scene is the time it was last activated
            scene: JsonObjectType = {
                "entity_id": state.entity_id,
                "name": state.name,
                "last_activated": None
                if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                else state.state,
            }
            if state.state == STATE_UNAVAILABLE:
                scene["available"] = False
            if entry := ent_reg.async_get(state.entity_id):
                if (area_id := er.async_get_effective_area_id(hass, entry)) and (
                    area := area_reg.async_get_area(area_id)
                ):
                    scene["area"] = area.name
                if (category_id := entry.categories.get(DOMAIN)) and (
                    category := cat_reg.async_get_category(
                        scope=DOMAIN, category_id=category_id
                    )
                ):
                    scene["category"] = category.name
                if labels := sorted(
                    label.name
                    for label_id in entry.labels
                    if (label := lab_reg.async_get_label(label_id))
                ):
                    scene["labels"] = list[JsonValueType](labels)
            scenes.append(scene)

        result: JsonObjectType = {"scenes": scenes, "total": len(states)}
        if (next_offset := offset + _LIMIT) < len(states):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


class GetConfigTool(Tool):
    """LLM Tool to get the configuration of a scene."""

    name = "scene__get_config"
    title = "Get scene configuration"
    description = (
        "Get the configuration of a scene: the state and attributes it sets on "
        "each entity. Only scenes made in Home Assistant have a configuration, "
        "not scenes that come from an integration. Use scene__list_scenes or "
        "search__search to find the entity_id. "
        "Editable configurations include the config_version required to update or delete them."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entity_id", description="The entity_id of the scene."
            ): cv.entity_domain(DOMAIN),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the configuration of the scene."""
        entity_id: str = self.parameters(tool_input.tool_args)["entity_id"]
        if (entry := er.async_get(hass).async_get(entity_id)) and (
            entry.platform == HOMEASSISTANT_DOMAIN
        ):
            try:
                stored = await async_get_config_editor(hass).async_get(entry.unique_id)
            except HomeAssistantError:
                # The scene stays loaded when its file can no longer be read.
                stored = None
            if stored is not None:
                return ToolResult(
                    data={
                        "entity_id": entity_id,
                        "config": stored,
                        "config_version": config_hash(stored),
                    }
                )
        if (component := hass.data.get(DATA_COMPONENT)) is None or (
            entity := component.get_entity(entity_id)
        ) is None:
            raise HomeAssistantError(f"Scene '{entity_id}' not found.")
        if not isinstance(entity, HomeAssistantScene):
            raise HomeAssistantError(
                f"Scene '{entity_id}' comes from an integration and has no "
                "configuration in Home Assistant."
            )

        scene_config = entity.scene_config
        config: dict[str, Any] = {"name": scene_config.name}
        if scene_config.id is not None:
            config["id"] = scene_config.id
        if scene_config.icon is not None:
            config["icon"] = scene_config.icon
        config["entities"] = {
            # An attribute named state must not hide the state the scene sets
            scene_entity_id: {**state.attributes, "state": state.state}
            for scene_entity_id, state in scene_config.states.items()
        }
        return ToolResult(
            data={
                "entity_id": entity_id,
                "config": json_loads_object(json_dumps(config)),
            }
        )


_CONFIG_VERSION = probatio.Required(
    "config_version",
    description=(
        "The config_version returned by scene__get_config. "
        "Pass it unchanged. If the configuration has changed "
        "since you read it, the operation will fail."
    ),
)

_CONFIG_DESCRIPTION = (
    "The complete configuration as a JSON object encoded as a string. "
    "Use name, optional icon and metadata, and entities mapping entity IDs to "
    "states or to objects with the state and its attributes side by side, like "
    '{"state": "on", "brightness": 128}. '
    "Use the attributes that the entity has in its state, not the parameters of "
    "an action: brightness is from 0 to 255, and brightness_pct has no effect."
)


def _invalid_config_result(err: probatio.Invalid) -> ToolResult:
    """Return the validation error, as the HTTP API does."""
    return ToolResult(data={"message": f"Message malformed: {err}"}, error=True)


class CreateSceneTool(Tool):
    """Create a scene in scenes.yaml."""

    name = "scene__create_scene"
    title = "Create scene"
    description = (
        "Create a scene. The result has no entity_id if loading takes long. "
        "Use scene__list_scenes to find it later."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required("config", description=_CONFIG_DESCRIPTION): probatio.All(
                str, probatio.FromJSONString(dict)
            ),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Validate and store the new scene."""
        args = self.parameters(tool_input.tool_args)
        config = args["config"]
        # A copied configuration still has the ID of the original.
        config.pop(CONF_ID, None)
        scene_id = random_uuid_hex()
        try:
            reload = await async_get_config_editor(hass).async_save(scene_id, config)
        except probatio.Invalid as err:
            return _invalid_config_result(err)
        # The entity is registered by the reload.
        await asyncio.wait([reload], timeout=_RELOAD_TIMEOUT)
        data: JsonObjectType = {"scene_id": scene_id}
        if entity_id := er.async_get(hass).async_get_entity_id(
            DOMAIN, HOMEASSISTANT_DOMAIN, scene_id
        ):
            data["entity_id"] = entity_id
        return ToolResult(data=data)


class UpdateSceneTool(Tool):
    """Update a stored scene."""

    name = "scene__update_scene"
    title = "Update scene"
    description = (
        "Replace the full configuration of a scene. Read it with "
        "scene__get_config first. If it changed, read it again and "
        "reapply the intended changes."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required("entity_id"): cv.entity_domain(DOMAIN),
            probatio.Required("config", description=_CONFIG_DESCRIPTION): probatio.All(
                str, probatio.FromJSONString(dict)
            ),
            _CONFIG_VERSION: str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Replace the revision read by the caller."""
        args = self.parameters(tool_input.tool_args)
        entity_id: str = args["entity_id"]
        entry = er.async_get(hass).async_get(entity_id)
        if entry is None or entry.platform != HOMEASSISTANT_DOMAIN:
            raise HomeAssistantError(f"Scene '{entity_id}' is not editable.")
        try:
            await async_get_config_editor(hass).async_save(
                entry.unique_id, args["config"], expected_hash=args["config_version"]
            )
        except probatio.Invalid as err:
            return _invalid_config_result(err)
        return ToolResult(data={"entity_id": entity_id})


class DeleteSceneTool(Tool):
    """Delete a stored scene."""

    name = "scene__delete_scene"
    title = "Delete scene"
    description = "Delete a scene from scenes.yaml and return its configuration."
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {probatio.Required("entity_id"): cv.entity_domain(DOMAIN), _CONFIG_VERSION: str}
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete the scene and remove its entity."""
        args = self.parameters(tool_input.tool_args)
        entity_id: str = args["entity_id"]
        entry = er.async_get(hass).async_get(entity_id)
        if entry is None or entry.platform != HOMEASSISTANT_DOMAIN:
            raise HomeAssistantError(f"Scene '{entity_id}' is not editable.")
        deleted = await async_get_config_editor(hass).async_delete(
            entry.unique_id, expected_hash=args["config_version"]
        )
        return ToolResult(data={"entity_id": entity_id, "deleted_config": deleted})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the scene LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[
            ListScenesTool(),
            GetConfigTool(),
            CreateSceneTool(),
            UpdateSceneTool(),
            DeleteSceneTool(),
        ]
    )
