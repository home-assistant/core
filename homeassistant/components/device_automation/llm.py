"""LLM tools for the device automation integration."""

from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from . import (
    DOMAIN,
    DeviceAutomationType,
    _async_get_device_automation_capabilities,
    async_get_device_automations,
)

_TYPES = {
    "triggers": DeviceAutomationType.TRIGGER,
    "conditions": DeviceAutomationType.CONDITION,
    "actions": DeviceAutomationType.ACTION,
}


async def _format_automation(
    hass: HomeAssistant,
    automation_type: DeviceAutomationType,
    automation: dict[str, Any],
) -> JsonObjectType:
    """Format a device automation for LLM consumption."""
    # The metadata is only used to sort the items in the UI
    item: JsonObjectType = {
        key: value for key, value in automation.items() if key != "metadata"
    }
    capabilities = await _async_get_device_automation_capabilities(
        hass, automation_type, automation
    )
    if extra_fields := capabilities.get("extra_fields"):
        item["extra_fields"] = extra_fields
    return item


class GetDeviceAutomationsTool(Tool):
    """LLM Tool to get the triggers, conditions and actions of a device."""

    name = "device_automation__get_automations"
    title = "Get device automations"
    description = (
        "Get the triggers, conditions and actions that a device offers to "
        "automations, like the button presses of a remote. Copy an item, without "
        "its 'extra_fields' key, into the triggers, conditions or actions of an "
        "automation. 'extra_fields' lists the keys that you can add to the item, "
        "like a duration or a brightness. Add the keys that are marked as "
        "required. Some items also need one of their optional keys, like "
        "'above' or 'below'. The entity_id of an item is the ID of the entity "
        "registry entry, which automations use. Use search__search to find the "
        "device_id."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required("device_id"): probatio.All(
                str, probatio.Strip, probatio.NonEmpty()
            ),
            probatio.Optional(
                "type",
                description=(
                    "Only get the triggers, conditions or actions (default: all)."
                ),
            ): probatio.In(list(_TYPES)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the device automations of the device."""
        args = self.parameters(tool_input.tool_args)
        device_id: str = args["device_id"]
        if dr.async_get(hass).async_get(device_id) is None:
            raise HomeAssistantError(f"Device '{device_id}' not found.")

        result: JsonObjectType = {"device_id": device_id}
        for key, automation_type in _TYPES.items():
            if args.get("type", key) != key:
                continue
            automations = (
                await async_get_device_automations(hass, automation_type, [device_id])
            )[device_id]
            result[key] = list[JsonValueType](
                [
                    await _format_automation(hass, automation_type, automation)
                    for automation in automations
                ]
            )
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the device automation LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetDeviceAutomationsTool()])
