"""LLM API of the ZHA integration."""

import asyncio
from collections import Counter
from contextlib import suppress
import logging
from typing import Any, override

import probatio
from zha.application.const import ATTR_DEVICE_IEEE
from zigpy.types import EUI64

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.llm import (
    LLMContext,
    StaticAPI,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    async_register_api,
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
    SIGNAL_DEVICE_RECONFIGURE_EVENT,
)
from .helpers import (
    AREA_ID,
    DEVICE_REG_ID,
    USER_GIVEN_NAME,
    ZHADeviceProxy,
    ZHAGatewayProxy,
    async_get_zha_main_device_entry,
    get_zha_gateway_proxy,
)

_LOGGER = logging.getLogger(__name__)

API_PROMPT = (
    "Tools to inspect the Zigbee network and its devices, and to reconfigure a device."
)

_MAX_DEVICES = 50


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


_RECONFIGURE_TIMEOUT = 60
_CONFIGURED_TIMEOUT = 600

_DEVICE_SCHEMA = probatio.Schema(
    {
        probatio.Optional("ieee", description="The Zigbee address of the device"): str,
        probatio.Optional(
            "device_id", description="The Home Assistant ID of the device"
        ): str,
    }
)


def _get_device_proxy(hass: HomeAssistant, args: dict[str, Any]) -> ZHADeviceProxy:
    """Return the Zigbee device with the given address or device ID."""
    if len(args) != 1:
        raise HomeAssistantError("Give exactly one of 'ieee' and 'device_id'.")
    proxies = _get_gateway_proxy(hass).device_proxies
    proxy: ZHADeviceProxy | None = None
    if (value := args.get("ieee")) is not None:
        try:
            ieee = EUI64.convert(value)
        except ValueError as err:
            raise HomeAssistantError(
                f"'{value}' is not a valid Zigbee address."
            ) from err
        proxy = proxies.get(ieee)
    else:
        value = args["device_id"]
        if entry := async_get_zha_main_device_entry(dr.async_get(hass), value):
            proxy = next(
                (
                    device_proxy
                    for device_proxy in proxies.values()
                    if device_proxy.device_id == entry.id
                ),
                None,
            )
    if proxy is None:
        raise HomeAssistantError(f"Zigbee device '{value}' not found.")
    return proxy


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
        "availability. The counts leave out the coordinator. A 'Router' is "
        "a device on mains power that passes messages on, and an "
        "'EndDevice' is mostly a battery device that talks through one "
        "router. Use this for a first look at a Zigbee problem, then "
        "zha__list_devices for the devices."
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
        "unavailable. 'ieee' is the Zigbee address of "
        "the device, 'nwk' its short address in the network, and 'device_id' "
        "its device in Home Assistant. 'lqi' and 'rssi' are the most "
        "recently reported link quality (0 to 255, where higher is better) "
        "and signal strength in dBm. Both can be null, and both can be "
        "older than 'last_seen'. The coordinator measures them, so they "
        "describe the link of the device itself only when it talks directly "
        "to the coordinator. For a device behind a router they describe the "
        "last router on the path: use the 'lqi' of the device in the "
        "neighbors of its router from zha__get_device. "
        "'last_seen' is the time of the last message in UTC, or null when "
        "Home Assistant has no message from the device. A battery "
        "device can be silent for hours and still be fine. Set "
        "'unavailable_only' to list only the devices that are not "
        "available. "
        f"Returns at most {_MAX_DEVICES} devices of 'total'. When there are "
        "more, 'next_offset' is set: pass it as 'offset' to get the next "
        "devices. Use zha__get_device for the neighbors and routes of one "
        "device."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "unavailable_only",
                description="Only list the devices that are not available",
            ): bool,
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
        offset: int = args["offset"]
        result: JsonObjectType = {
            "devices": list[JsonValueType](devices[offset : offset + _MAX_DEVICES]),
            "total": len(devices),
        }
        if (next_offset := offset + _MAX_DEVICES) < len(devices):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


class GetDeviceTool(Tool):
    """LLM Tool to read the Zigbee details of one device."""

    name = "zha__get_device"
    title = "Get Zigbee device"
    description = (
        "Read the Zigbee details of one device, by its 'ieee' address or its "
        "'device_id' from zha__list_devices: the data of the list, plus the "
        "device types of its endpoints, whether a quirk is applied, and its "
        "place in the network. 'neighbors' are the devices that a router "
        "or the coordinator hears directly, each with the link quality "
        "'lqi' and the relationship: a 'Child' is a device that talks "
        "through this one, a 'Sibling' is another router or the "
        "coordinator. 'routes' are the next hops to other devices, and only "
        "those with the 'route_status' 'Active' are valid. 'dest_nwk' and "
        "'next_hop' are the 'nwk' addresses of devices from "
        "zha__list_devices. End devices have no neighbors and routes of "
        "their own: to find what an end device talks through, look for it "
        "as a 'Child' in the neighbors of the routers and the coordinator. "
        "Both tables are stored from the last scan of the routers and the "
        "coordinator, so they can be hours old, and they can be empty when "
        "no scan data is available. Give exactly one of "
        "the two. The 'device_id' of a part of a device, such as one gang of "
        "a switch, returns the Zigbee device it belongs to."
    )
    parameters = _DEVICE_SCHEMA
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the details of one device."""
        proxy = _get_device_proxy(hass, self.parameters(tool_input.tool_args))
        info = proxy.zha_device_info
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


class ReconfigureDeviceTool(Tool):
    """LLM Tool to reconfigure a Zigbee device."""

    name = "zha__reconfigure_device"
    title = "Reconfigure Zigbee device"
    description = (
        "Reconfigure one Zigbee device, by its 'ieee' address or its "
        "'device_id' from zha__list_devices. Home Assistant interviews the "
        "device again, then binds its clusters and sets up its reporting "
        "again. Use this when a device is on the network but its entities do "
        "not update or miss values. The device stays on the network and "
        "keeps its entities. A battery device must be awake: ask the user to "
        "press a button on it right before the call. 'reinterviewed' is "
        "false when the device did not answer the interview, and then "
        "nothing changed, or when 'completed' is false and the interview is "
        "not done yet. 'bindings' and 'reporting' show the result for "
        "each cluster. 'completed' is false when the device was not done "
        f"after {_RECONFIGURE_TIMEOUT} seconds: Home Assistant then goes on "
        "in the background. The coordinator cannot be reconfigured. Give "
        "exactly one of the two."
    )
    parameters = _DEVICE_SCHEMA
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=True
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Reconfigure the device and return what it answered."""
        device = _get_device_proxy(hass, self.parameters(tool_input.tool_args)).device
        if device.is_active_coordinator:
            raise HomeAssistantError("The coordinator cannot be reconfigured.")
        gateway_proxy = _get_gateway_proxy(hass)
        gateway = gateway_proxy.gateway
        zigpy_device = device.device

        bindings: list[JsonValueType] = []
        reporting: list[JsonValueType] = []
        configured = asyncio.Event()
        reinterviewed = False

        @callback
        def handle_event(event: dict[str, Any]) -> None:
            """Collect the progress of the reconfiguration."""
            if event[ATTR_DEVICE_IEEE] != str(device.ieee):
                return
            if event["type"] == "zha_channel_cfg_done":
                configured.set()
                return
            data = event["zha_channel_msg_data"]
            if event["type"] == "zha_channel_bind":
                bindings.append(
                    {
                        "cluster_name": data["cluster_name"],
                        "cluster_id": data["cluster_id"],
                        "success": data["success"],
                    }
                )
                return
            reporting.append(
                {
                    "cluster_name": data["cluster_name"],
                    "cluster_id": data["cluster_id"],
                    "attributes": {
                        name: attribute["status"]
                        for name, attribute in data["attributes"].items()
                    },
                }
            )

        @callback
        def log_late_failure(task: asyncio.Task[None]) -> None:
            """Log a failure that the tool can no longer return."""
            if not task.cancelled() and (err := task.exception()):
                _LOGGER.warning(
                    "Zigbee device '%s' could not be reconfigured: %s",
                    device.ieee,
                    err,
                )

        async def reconfigure() -> None:
            """Interview the device and wait until it is configured again."""
            nonlocal reinterviewed
            await gateway.async_reinterview_device(device.ieee)
            # zigpy registers a temporary device during the interview, so only
            # a replaced device after the interview means it answered
            reinterviewed = (
                gateway.application_controller.devices.get(device.ieee)
                is not zigpy_device
            )
            # Home Assistant misses the end of the configuration when ZHA
            # replaces the device during the interview, so do not wait forever
            with suppress(TimeoutError):
                async with asyncio.timeout(_CONFIGURED_TIMEOUT):
                    await configured.wait()

        unsubscribe = async_dispatcher_connect(
            hass, SIGNAL_DEVICE_RECONFIGURE_EVENT, handle_event
        )
        # The task is not cancelled at the timeout, so the device is not left
        # half configured. An unload of the config entry cancels it.
        task = gateway_proxy.config_entry.async_create_background_task(
            hass, reconfigure(), f"zha reconfigure {device.ieee}"
        )
        task.add_done_callback(lambda _: unsubscribe())
        try:
            done, _ = await asyncio.wait([task], timeout=_RECONFIGURE_TIMEOUT)
        finally:
            # A cancelled tool call does not stop the reconfiguration either
            if not task.done():
                task.add_done_callback(log_late_failure)
        if task.cancelled():
            raise HomeAssistantError(
                "The Zigbee network was unloaded during the reconfiguration."
            )
        if done and (err := task.exception()):
            raise HomeAssistantError(
                f"Zigbee device '{device.ieee}' could not be reconfigured: {err}"
            ) from err

        return ToolResult(
            data={
                "ieee": str(device.ieee),
                "completed": bool(done),
                "reinterviewed": reinterviewed,
                # The reconfiguration can go on after the timeout
                "bindings": bindings.copy(),
                "reporting": reporting.copy(),
            }
        )


@callback
def async_register_llm_api(hass: HomeAssistant) -> None:
    """Register the Zigbee LLM API."""
    async_register_api(
        hass,
        StaticAPI(
            hass=hass,
            id=DOMAIN,
            name="Zigbee",
            requires_admin=True,
            api_prompt=API_PROMPT,
            tools=[
                GetNetworkTool(),
                ListDevicesTool(),
                GetDeviceTool(),
                ReconfigureDeviceTool(),
            ],
        ),
    )
