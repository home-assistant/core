"""LLM tools for the ZHA integration."""

from collections import Counter
from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .api import async_get_radio_type
from .const import (
    ATTR_ACTIVE_COORDINATOR,
    ATTR_AVAILABLE,
    ATTR_DEVICE_TYPE,
    ATTR_ENDPOINT_NAMES,
    ATTR_IEEE,
    ATTR_LQI,
    ATTR_NEIGHBORS,
    ATTR_NWK,
    ATTR_POWER_SOURCE,
    ATTR_QUIRK_APPLIED,
    ATTR_QUIRK_CLASS,
    ATTR_ROUTES,
    ATTR_RSSI,
    DOMAIN,
)
from .helpers import (
    AREA_ID,
    DEVICE_REG_ID,
    USER_GIVEN_NAME,
    ZHAGatewayProxy,
    get_zha_gateway_proxy,
)


def _get_gateway_proxy(hass: HomeAssistant) -> ZHAGatewayProxy:
    """Return the gateway of the Zigbee network."""
    try:
        gateway_proxy = get_zha_gateway_proxy(hass)
    except ValueError as err:
        raise HomeAssistantError("The Zigbee network is not loaded.") from err
    # The gateway stays in place after a failed setup
    if gateway_proxy.config_entry.state is not ConfigEntryState.LOADED:
        raise HomeAssistantError("The Zigbee network is not loaded.")
    return gateway_proxy


def _device_summary(info: dict[str, Any], last_seen: float | None) -> JsonObjectType:
    """Return what the list shows of a device."""
    return {
        "ieee": info[ATTR_IEEE],
        "nwk": f"0x{info[ATTR_NWK]:04X}",
        "device_id": info.get(DEVICE_REG_ID),
        "name": info.get(USER_GIVEN_NAME) or info["name"],
        "manufacturer": info["manufacturer"],
        "model": info["model"],
        "area_id": info.get(AREA_ID),
        "device_type": info[ATTR_DEVICE_TYPE],
        "coordinator": info[ATTR_ACTIVE_COORDINATOR],
        "power_source": info[ATTR_POWER_SOURCE],
        "available": info[ATTR_AVAILABLE],
        # The time in the device info is local time, and the current time
        # when the device was never seen.
        "last_seen": dt_util.utc_from_timestamp(last_seen).isoformat()
        if last_seen is not None
        else None,
        "lqi": info[ATTR_LQI],
        "rssi": info[ATTR_RSSI],
    }


class GetNetworkTool(Tool):
    """LLM Tool to read the state of the Zigbee network."""

    name = "zha__get_network"
    title = "Get Zigbee network"
    description = (
        "Read the state of the Zigbee network of the Zigbee Home Automation "
        "integration: the radio type, the channel, the PAN IDs, the "
        "coordinator, and how many devices the network has by type and by "
        "availability. A 'Router' is a device on mains power that passes "
        "messages on, and an 'EndDevice' is mostly a battery device that "
        "talks through one router. Use this for a first look at a Zigbee "
        "problem, then zha__list_devices for the devices."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the network state without its keys."""
        gateway_proxy = _get_gateway_proxy(hass)
        state = gateway_proxy.gateway.application_controller.state
        devices = [
            proxy.device.device_info
            for proxy in gateway_proxy.device_proxies.values()
            if not proxy.device.is_active_coordinator
        ]
        return ToolResult(
            data={
                "radio_type": async_get_radio_type(
                    hass, gateway_proxy.config_entry
                ).name,
                "channel": state.network_info.channel,
                "pan_id": f"0x{state.network_info.pan_id:04X}",
                "extended_pan_id": str(state.network_info.extended_pan_id),
                "coordinator": {
                    "ieee": str(state.node_info.ieee),
                    "manufacturer": state.node_info.manufacturer,
                    "model": state.node_info.model,
                    "version": state.node_info.version,
                },
                "devices": {
                    "total": len(devices),
                    "available": sum(device.available for device in devices),
                    "unavailable": sum(not device.available for device in devices),
                    "by_type": dict(Counter(device.device_type for device in devices)),
                },
            }
        )


class ListDevicesTool(Tool):
    """LLM Tool to list the Zigbee devices."""

    name = "zha__list_devices"
    title = "List Zigbee devices"
    description = (
        "List the devices of the Zigbee network with their signal and "
        "availability, sorted by name. Use this to find devices that are "
        "unavailable or have a weak signal. 'ieee' is the Zigbee address of "
        "the device, 'nwk' its short address in the network, and 'device_id' "
        "its device in Home Assistant. 'lqi' and 'rssi' are the most "
        "recently reported link quality (0 to 255, where higher is better) "
        "and signal strength in dBm. Both can be null, and both can be "
        "older than 'last_seen'. "
        "'last_seen' is the time of the last message in UTC, or null when "
        "Home Assistant has no message from the device. A battery "
        "device can be silent for hours and still be fine. Set "
        "'unavailable_only' to list only the devices that are not "
        "available. Use zha__get_device for the neighbors and routes of one "
        "device."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "unavailable_only",
                description="Only list the devices that are not available",
            ): bool,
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
        """Return the devices."""
        args = self.parameters(tool_input.tool_args)
        unavailable_only = args.get("unavailable_only", False)
        devices = [
            _device_summary(info, proxy.device.last_seen)
            for proxy in _get_gateway_proxy(hass).device_proxies.values()
            if not (
                (info := proxy.zha_device_info)[ATTR_AVAILABLE] and unavailable_only
            )
        ]
        devices.sort(
            key=lambda device: (str(device["name"]).casefold(), str(device["ieee"]))
        )
        return ToolResult(data={"devices": list[JsonValueType](devices)})


class GetDeviceTool(Tool):
    """LLM Tool to read the Zigbee details of one device."""

    name = "zha__get_device"
    title = "Get Zigbee device"
    description = (
        "Read the Zigbee details of one device, by its 'ieee' address or its "
        "'device_id' from zha__list_devices: the data of the list, plus the "
        "device types of its endpoints, whether a quirk is applied, and its "
        "place in the network. 'neighbors' are the devices it hears "
        "directly, each with the link quality 'lqi' and the relationship "
        "(a 'Child' talks through this device, a 'Parent' is the router "
        "this device talks through). 'routes' are the next hops it uses to "
        "reach other devices: 'dest_nwk' and 'next_hop' are the 'nwk' "
        "addresses of devices from zha__list_devices. Both tables are "
        "stored from the last scan of the routers and the coordinator, and "
        "can be empty when no scan data is available. Give exactly one of "
        "the two."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "ieee", description="The Zigbee address of the device"
            ): str,
            probatio.Optional(
                "device_id", description="The Home Assistant ID of the device"
            ): str,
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
        """Return the details of one device."""
        args = self.parameters(tool_input.tool_args)
        if len(args) != 1:
            raise HomeAssistantError("Give exactly one of 'ieee' and 'device_id'.")
        key, value = next(iter(args.items()))
        key = ATTR_IEEE if key == "ieee" else DEVICE_REG_ID
        for proxy in _get_gateway_proxy(hass).device_proxies.values():
            if (info := proxy.zha_device_info).get(key) == value:
                break
        else:
            raise HomeAssistantError(f"Zigbee device '{value}' not found.")

        return ToolResult(
            data={
                **_device_summary(info, proxy.device.last_seen),
                "quirk_applied": info[ATTR_QUIRK_APPLIED],
                "quirk_class": info[ATTR_QUIRK_CLASS],
                "endpoint_names": [
                    endpoint["name"] for endpoint in info[ATTR_ENDPOINT_NAMES]
                ],
                "neighbors": info[ATTR_NEIGHBORS],
                "routes": info[ATTR_ROUTES],
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the ZHA LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetNetworkTool(), ListDevicesTool(), GetDeviceTool()])
