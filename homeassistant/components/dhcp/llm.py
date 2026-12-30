"""LLM tools for the DHCP Discovery integration."""

from ipaddress import ip_address
from typing import override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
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

from .const import DOMAIN, HOSTNAME, IP_ADDRESS
from .helpers import async_get_address_data_internal

_MAX_DEVICES = 50


class ListDevicesTool(Tool):
    """LLM Tool to list the devices seen on the local network."""

    name = "dhcp__list_devices"
    title = "List devices on the local network"
    description = (
        "List the devices that Home Assistant has seen on the local network "
        "since it started, each with its MAC address, IP address and "
        "hostname. Home Assistant learns them from DHCP requests, from a "
        "scan of the network and from device trackers, so the list is not "
        "complete and an address can be old. This includes "
        "devices that no integration uses. Use this to find the IP address "
        "of a device or to check whether Home Assistant has seen a device. "
        "The devices are sorted by IP address. Returns at most "
        f"{_MAX_DEVICES} devices of 'total'. When there are more, "
        "'next_offset' is set: pass it as 'offset' to get the next devices."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "offset", default=0, description="The number of devices to skip"
            ): probatio.All(int, probatio.Range(min=0)),
        }
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the devices seen on the network."""
        offset: int = self.parameters(tool_input.tool_args)["offset"]
        devices: list[JsonObjectType] = sorted(
            (
                {
                    "mac_address": dr.format_mac(mac_address).upper(),
                    "ip_address": data[IP_ADDRESS],
                    "hostname": data[HOSTNAME],
                }
                for mac_address, data in async_get_address_data_internal(hass).items()
            ),
            key=_sort_key,
        )
        result: JsonObjectType = {
            "devices": list[JsonValueType](devices[offset : offset + _MAX_DEVICES]),
            "total": len(devices),
        }
        if (next_offset := offset + _MAX_DEVICES) < len(devices):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


def _sort_key(device: JsonObjectType) -> tuple[int, int]:
    """Return a key that sorts IP addresses by their value."""
    address = ip_address(str(device["ip_address"]))
    return (address.version, int(address))


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the DHCP LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListDevicesTool()])
