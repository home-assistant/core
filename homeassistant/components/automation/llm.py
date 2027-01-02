"""LLM tools for the automation integration."""

import asyncio
from datetime import datetime
from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant, callback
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
from homeassistant.helpers.validation_errors import (
    ValidationErrors,
    validation_errors_as_dicts,
)
from homeassistant.util.json import JsonObjectType, JsonValueType, json_loads_object
from homeassistant.util.uuid import random_uuid_hex

from .config import async_get_config_editor
from .const import DATA_COMPONENT, DOMAIN, AutomationEntityStateAttribute

_LIMIT = 50
_RELOAD_TIMEOUT = 5


class ListAutomationsTool(Tool):
    """LLM Tool to list the automations."""

    name = "automation__list_automations"
    title = "List automations"
    description = (
        "List the automations, sorted by name, with their state, when they were "
        "last triggered, their description, area, category and labels. An automation that is off ignores "
        "its triggers but can still be run by hand, and one that is unavailable "
        "has an error in its configuration. "
        f"Returns at most {_LIMIT} automations per call."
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
                    "Number of automations to skip. Use the next_offset of the "
                    "previous result."
                ),
                default=0,
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=0)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return a page of the automations."""
        offset: int = self.parameters(tool_input.tool_args)["offset"]
        states = sorted(
            hass.states.async_all(DOMAIN),
            key=lambda state: (state.name.casefold(), state.entity_id),
        )
        component = hass.data.get(DATA_COMPONENT)
        ent_reg = er.async_get(hass)
        area_reg = ar.async_get(hass)
        cat_reg = cr.async_get(hass)
        lab_reg = lr.async_get(hass)

        automations: list[JsonValueType] = []
        for state in states[offset : offset + _LIMIT]:
            last_triggered = state.attributes.get(
                AutomationEntityStateAttribute.LAST_TRIGGERED
            )
            automation: JsonObjectType = {
                "entity_id": state.entity_id,
                "name": state.name,
                "state": state.state,
                "last_triggered": last_triggered.isoformat()
                if isinstance(last_triggered, datetime)
                else None,
            }
            if (
                component is not None
                and (entity := component.get_entity(state.entity_id)) is not None
                and entity.raw_config
                and (description := entity.raw_config.get("description"))
                not in (None, "")
            ):
                # The raw configuration is not validated, so it may hold a number
                automation["description"] = str(description)
            if entry := ent_reg.async_get(state.entity_id):
                if (area_id := er.async_get_effective_area_id(hass, entry)) and (
                    area := area_reg.async_get_area(area_id)
                ):
                    automation["area"] = area.name
                if (category_id := entry.categories.get(DOMAIN)) and (
                    category := cat_reg.async_get_category(
                        scope=DOMAIN, category_id=category_id
                    )
                ):
                    automation["category"] = category.name
                if labels := sorted(
                    label.name
                    for label_id in entry.labels
                    if (label := lab_reg.async_get_label(label_id))
                ):
                    automation["labels"] = list[JsonValueType](labels)
            automations.append(automation)

        result: JsonObjectType = {"automations": automations, "total": len(states)}
        if (next_offset := offset + _LIMIT) < len(states):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


class GetConfigTool(Tool):
    """LLM Tool to get the configuration of an automation."""

    name = "automation__get_config"
    title = "Get automation configuration"
    description = (
        "Get the configuration of an automation: its triggers, conditions and "
        "actions, or the blueprint it uses with its inputs. Use "
        "automation__list_automations or search__search to find the entity_id. "
        "Editable configurations include the config_version required to update or delete them."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entity_id", description="The entity_id of the automation."
            ): cv.entity_domain(DOMAIN),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the configuration of the automation."""
        entity_id: str = self.parameters(tool_input.tool_args)["entity_id"]
        if entry := er.async_get(hass).async_get(entity_id):
            try:
                stored = await async_get_config_editor(hass).async_get(entry.unique_id)
            except HomeAssistantError:
                # The automation stays loaded when its file can no longer be read.
                stored = None
            if stored is not None:
                return ToolResult(
                    data={
                        "entity_id": entity_id,
                        "config": stored,
                        "config_version": config_hash(stored),
                    }
                )
        if (
            (component := hass.data.get(DATA_COMPONENT)) is None
            or (entity := component.get_entity(entity_id)) is None
            or (config := entity.raw_blueprint_inputs or entity.raw_config) is None
        ):
            raise HomeAssistantError(f"Automation '{entity_id}' not found.")
        return ToolResult(
            data={
                "entity_id": entity_id,
                "config": json_loads_object(json_dumps(config)),
            }
        )


_CONFIG_VERSION = probatio.Required(
    "config_version",
    description=(
        "The config_version returned by automation__get_config. "
        "Pass it unchanged. If the configuration has changed "
        "since you read it, the operation will fail."
    ),
)

_CONFIG_DESCRIPTION = (
    "The complete configuration as a JSON object encoded as a string. "
    "Use alias, triggers, conditions and actions, or alias and use_blueprint "
    "with path and input."
)


def _invalid_config_result(err: probatio.Invalid | ValidationErrors) -> ToolResult:
    """Return all validation errors, as the HTTP API does."""
    data: dict[str, Any] = {
        "message": f"Message malformed: {err}",
        "errors": validation_errors_as_dicts(err),
    }
    return ToolResult(data=data, error=True)


class CreateAutomationTool(Tool):
    """Create an automation in automations.yaml."""

    name = "automation__create_automation"
    title = "Create automation"
    description = (
        "Create an automation. The result has no entity_id if loading takes long. "
        "Use automation__list_automations to find it later."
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
        """Validate and store the new automation."""
        args = self.parameters(tool_input.tool_args)
        config = args["config"]
        # A copied configuration still has the ID of the original.
        config.pop(CONF_ID, None)
        automation_id = random_uuid_hex()
        try:
            reload = await async_get_config_editor(hass).async_save(
                automation_id, config
            )
        except (probatio.Invalid, ValidationErrors) as err:
            return _invalid_config_result(err)
        # The entity is registered by the reload.
        await asyncio.wait([reload], timeout=_RELOAD_TIMEOUT)
        data: JsonObjectType = {"automation_id": automation_id}
        if entity_id := er.async_get(hass).async_get_entity_id(
            DOMAIN, DOMAIN, automation_id
        ):
            data["entity_id"] = entity_id
        return ToolResult(data=data)


class UpdateAutomationTool(Tool):
    """Update a stored automation."""

    name = "automation__update_automation"
    title = "Update automation"
    description = (
        "Replace the full configuration of an automation. Read it with "
        "automation__get_config first. If it changed, read it again and "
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
        if entry is None:
            raise HomeAssistantError(f"Automation '{entity_id}' not found.")
        try:
            await async_get_config_editor(hass).async_save(
                entry.unique_id, args["config"], expected_hash=args["config_version"]
            )
        except (probatio.Invalid, ValidationErrors) as err:
            return _invalid_config_result(err)
        return ToolResult(data={"entity_id": entity_id})


class DeleteAutomationTool(Tool):
    """Delete a stored automation."""

    name = "automation__delete_automation"
    title = "Delete automation"
    description = (
        "Delete an automation from automations.yaml and return its configuration."
    )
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
        """Delete the automation and remove its entity."""
        args = self.parameters(tool_input.tool_args)
        entity_id: str = args["entity_id"]
        entry = er.async_get(hass).async_get(entity_id)
        if entry is None:
            raise HomeAssistantError(f"Automation '{entity_id}' not found.")
        deleted = await async_get_config_editor(hass).async_delete(
            entry.unique_id, expected_hash=args["config_version"]
        )
        return ToolResult(data={"entity_id": entity_id, "deleted_config": deleted})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the automation LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[
            ListAutomationsTool(),
            GetConfigTool(),
            CreateAutomationTool(),
            UpdateAutomationTool(),
            DeleteAutomationTool(),
        ]
    )
