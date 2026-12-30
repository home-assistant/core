"""LLM tools for the Modbus integration."""

from typing import override

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .connection import ModbusEndpoint, async_get_connection_info
from .const import DATA_MODBUS_HUBS, DOMAIN


def _connection(
    endpoint: ModbusEndpoint, connected: bool, used_by: list[JsonValueType]
) -> JsonObjectType:
    """Return what the list shows of a connection."""
    return {
        "type": endpoint[0],
        "address": endpoint[1],
        # A serial connection has no port number
        "port": endpoint[2] if len(endpoint) > 2 else None,
        "connected": connected,
        "used_by": used_by,
    }


class ListConnectionsTool(Tool):
    """LLM Tool to list the Modbus connections."""

    name = "modbus__list_connections"
    title = "List Modbus connections"
    description = (
        "List the Modbus connections that Home Assistant keeps open, and "
        "what uses them. Use this to check whether the transport link is up "
        "and which integrations share it. This does not show whether "
        "individual Modbus units are responding. 'type' is "
        "the transport, for example 'tcp' or 'serial'. 'address' is the "
        "host, or the serial port of a serial connection, and 'port' is "
        "null for a serial connection. 'connected' is false when the "
        "connection is down. 'used_by' has the config entries that use the "
        "connection, each with the 'unit_ids' (also called slave or device "
        "addresses) it talks to. 'domain' and 'title' are null for a config "
        "entry that no longer exists. A hub from the YAML configuration has its "
        "'hub' name there instead of a config entry, and is always listed "
        "as a connection of its own."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the shared connections, then the hubs from YAML."""
        connections: list[JsonValueType] = []
        for info in async_get_connection_info(hass):
            used_by: list[JsonValueType] = []
            for entry_id, unit_ids in info.units.items():
                # An entry that was removed after its unload failed keeps its units
                entry = hass.config_entries.async_get_entry(entry_id)
                used_by.append(
                    {
                        "config_entry_id": entry_id,
                        "domain": entry.domain if entry else None,
                        "title": entry.title if entry else None,
                        "unit_ids": list[JsonValueType](unit_ids),
                    }
                )
            connections.append(_connection(info.endpoint, info.connected, used_by))
        connections.extend(
            _connection(
                hub.endpoint,
                hub.connected,
                [{"hub": name, "unit_ids": list[JsonValueType](hub.units)}],
            )
            for name, hub in hass.data.get(DATA_MODBUS_HUBS, {}).items()
        )
        return ToolResult(data={"connections": connections})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the Modbus LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListConnectionsTool()])
