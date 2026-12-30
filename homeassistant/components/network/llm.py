"""LLM tools for the Network Configuration integration."""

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
from homeassistant.util.json import JsonValueType

from .const import DOMAIN
from .network import async_get_network


class GetAdaptersTool(Tool):
    """LLM Tool to read the network adapters."""

    name = "network__get_adapters"
    title = "Get network adapters"
    description = (
        "Read the network adapters of the system that Home Assistant runs "
        "on, with their IP addresses in CIDR notation. Home Assistant reads "
        "the adapters when it starts, so a later change of an adapter or an "
        "address can be missing. Use this when devices are not discovered "
        "or a protocol that needs the local network, such as Matter or "
        "HomeKit, does not work. 'enabled' is true for the adapters that "
        "Home Assistant uses for discovery and for its own announcements. "
        "'default' is true for the adapter that the system uses to send "
        "mDNS, which is not always the adapter with the default route. "
        "'auto' is true for the adapters that Home Assistant enables when "
        "it selects them itself. 'configured_adapters' has the names that "
        "the user selected, and is empty when the user selected none. Home "
        "Assistant selects the adapters itself when that list is empty or "
        "when no adapter has one of its names."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the adapters and the selection of the user."""
        network = await async_get_network(hass)
        adapters: list[JsonValueType] = [
            {
                "name": adapter["name"],
                "enabled": adapter["enabled"],
                "default": adapter["default"],
                "auto": adapter["auto"],
                "ipv4": [
                    f"{address['address']}/{address['network_prefix']}"
                    for address in adapter["ipv4"]
                ],
                "ipv6": [
                    f"{address['address']}/{address['network_prefix']}"
                    for address in adapter["ipv6"]
                ],
            }
            for adapter in network.adapters
        ]
        return ToolResult(
            data={
                "adapters": adapters,
                "configured_adapters": list[JsonValueType](network.configured_adapters),
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the network LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetAdaptersTool()])
