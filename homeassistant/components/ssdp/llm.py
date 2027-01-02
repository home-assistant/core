"""LLM tools for the SSDP integration."""

from typing import override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_FRIENDLY_NAME,
    ATTR_UPNP_MANUFACTURER,
    ATTR_UPNP_MODEL_NAME,
    SsdpServiceInfo,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DOMAIN, SSDP_SCANNER
from .scanner import Scanner, SsdpChange

_MAX_DEVICES = 50


class ListDevicesTool(Tool):
    """LLM Tool to list the devices discovered with SSDP."""

    name = "ssdp__list_devices"
    title = "List SSDP devices"
    description = (
        "List the devices on the local network that announce themselves "
        "with SSDP (UPnP), such as TVs, media players, routers and bridges. "
        "This includes devices that no integration uses. Use this to check "
        "whether Home Assistant sees a device on the network. Each device "
        "has its name, manufacturer and model when the device gives them, "
        "its 'udn', the 'location' of its description, and the "
        "'search_targets' it announced. Home Assistant requests the "
        "description from a device when it has not read it yet. The devices "
        "are sorted by name. "
        f"Returns at most {_MAX_DEVICES} devices of 'total'. When there are "
        "more, 'next_offset' is set: pass it as 'offset' to get the next "
        "devices."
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
        """Return the devices, each with its search targets."""
        offset: int = self.parameters(tool_input.tool_args)["offset"]
        scanner: Scanner = hass.data[DOMAIN][SSDP_SCANNER]
        infos: list[SsdpServiceInfo] = []

        @callback
        def _async_collect(info: SsdpServiceInfo, change: SsdpChange) -> None:
            infos.append(info)

        # The scanner calls a new callback for every device it has seen
        (await scanner.async_register_callback(HassJob(_async_collect), None))()

        by_device: dict[str, JsonObjectType] = {}
        targets: dict[str, set[str]] = {}
        for info in infos:
            key = info.ssdp_udn or info.ssdp_usn
            by_device.setdefault(
                key,
                {
                    "name": info.upnp.get(ATTR_UPNP_FRIENDLY_NAME),
                    "manufacturer": info.upnp.get(ATTR_UPNP_MANUFACTURER),
                    "model": info.upnp.get(ATTR_UPNP_MODEL_NAME),
                    "udn": info.ssdp_udn,
                    "location": info.ssdp_location,
                },
            )
            targets.setdefault(key, set()).add(info.ssdp_st)
        devices: list[JsonObjectType] = sorted(
            (
                {**device, "search_targets": list[JsonValueType](sorted(targets[key]))}
                for key, device in by_device.items()
            ),
            key=lambda device: (
                str(device["name"] or "").casefold(),
                str(device["udn"]),
                str(device["location"]),
            ),
        )
        result: JsonObjectType = {
            "devices": list[JsonValueType](devices[offset : offset + _MAX_DEVICES]),
            "total": len(devices),
        }
        if (next_offset := offset + _MAX_DEVICES) < len(devices):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the SSDP LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListDevicesTool()])
