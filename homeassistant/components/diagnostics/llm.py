"""LLM tools for the diagnostics integration."""

import json
from typing import override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.json import ExtendedJSONEncoder, json_dumps
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from . import _DIAGNOSTICS_DATA, _async_get_issues, _async_get_payload
from .const import DOMAIN

# The number of characters of JSON that the tool returns at most
_MAX_SIZE = 20000


def _size(value: JsonValueType) -> int:
    """Return the number of characters of a value as JSON."""
    return len(json_dumps(value))


def _resolve(value: JsonValueType, pointer: str) -> JsonValueType:
    """Return the value that a JSON Pointer (RFC 6901) points to."""
    if not pointer:
        return value
    if not pointer.startswith("/"):
        raise HomeAssistantError("The pointer must be empty or start with '/'.")
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif (
            isinstance(value, list)
            and key.isascii()
            and key.isdecimal()
            and int(key) < len(value)
        ):
            value = value[int(key)]
        else:
            raise HomeAssistantError(f"The pointer '{pointer}' has no '{key}'.")
    return value


def _outline(value: JsonValueType) -> JsonObjectType:
    """Return the shape of a value that is too large to return."""
    if isinstance(value, dict):
        return {
            "type": "object",
            "sizes": {key: _size(item) for key, item in value.items()},
        }
    if isinstance(value, list):
        return {"type": "array", "length": len(value)}
    text = str(value)
    return {"type": "string", "length": len(text), "start": text[:_MAX_SIZE]}


class GetConfigEntryDiagnosticsTool(Tool):
    """LLM Tool to get the diagnostics of a config entry."""

    name = "diagnostics__get_config_entry_diagnostics"
    title = "Get config entry diagnostics"
    description = (
        "Get the diagnostics of a config entry of an integration, the same data "
        "that the user can download: the data that the integration gives to find "
        "the cause of a problem, with secrets redacted, the repair issues and the "
        "manifest of the integration, and the system info. Get the entry_id with "
        "config__get_config_entries. Diagnostics that are too large are returned "
        "as an outline with the size of each part: get a part with the pointer."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entry_id", description="The entry_id of the config entry."
            ): str,
            probatio.Optional(
                "pointer",
                description=(
                    "JSON Pointer to the part of the diagnostics to return, like "
                    "'/data/devices/0'. Without it, everything is returned."
                ),
                default="",
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the diagnostics of the config entry."""
        args = self.parameters(tool_input.tool_args)
        entry_id: str = args["entry_id"]
        pointer: str = args["pointer"]

        if (config_entry := hass.config_entries.async_get_entry(entry_id)) is None:
            raise HomeAssistantError(f"Config entry '{entry_id}' not found.")
        domain = config_entry.domain
        info = hass.data[_DIAGNOSTICS_DATA].platforms.get(domain)
        if info is None or info.config_entry_diagnostics is None:
            raise HomeAssistantError(
                f"The integration '{domain}' has no diagnostics for a config entry."
            )

        try:
            data = await info.config_entry_diagnostics(hass, config_entry)
        except Exception as err:
            # An integration can fail in any way, mostly when the entry is not loaded
            raise HomeAssistantError(
                f"The integration '{domain}' failed to give its diagnostics, the "
                f"state of the config entry is '{config_entry.state.value}': {err!r}"
            ) from err

        payload = await _async_get_payload(
            hass,
            data,
            _async_get_issues(hass, config_entry, info.issue_keys_to_redact),
            domain,
        )
        try:
            diagnostics = json.loads(json.dumps(payload, cls=ExtendedJSONEncoder))
        except TypeError as err:
            raise HomeAssistantError(
                f"The diagnostics of the integration '{domain}' are not valid: {err}"
            ) from err

        part = _resolve(diagnostics, pointer)
        if _size(part) <= _MAX_SIZE:
            return ToolResult(data={"diagnostics": part})
        return ToolResult(
            data={
                "outline": _outline(part),
                "instructions": (
                    "This part of the diagnostics is too large. Get a part of it: "
                    f"add '/<key>' or '/<index>' to the pointer '{pointer}'."
                ),
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the diagnostics LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetConfigEntryDiagnosticsTool()])
