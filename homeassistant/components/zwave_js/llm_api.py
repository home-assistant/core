"""LLM API for the Z-Wave JS integration."""

from contextlib import suppress
from typing import TYPE_CHECKING, override

import probatio
from zwave_js_server.client import Client as ZwaveClient
from zwave_js_server.const import CommandClass, NodeStatus
from zwave_js_server.const.command_class.notification import (
    PowerManagementNotificationEvent,
)
from zwave_js_server.exceptions import RssiErrorReceived
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.node import Node as ZwaveNode
from zwave_js_server.model.statistics import RouteStatistics
from zwave_js_server.model.value import get_value_id_str

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.llm import (
    API,
    APIInstance,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    async_register_api,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DOMAIN
from .helpers import (
    async_get_node_from_device_id,
    get_device_id,
    get_home_and_node_id_from_device_entry,
)
from .models import ZwaveJSConfigEntry

LLM_API_NAME = "Z-Wave"
API_PROMPT = (
    "Tools to check the status of the Z-Wave networks and their devices, for "
    "example when a Z-Wave device is unavailable or does not respond."
)

_MAINS_STATUS_STATES = {
    PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_DISCONNECTED,
    PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED,
}


def _error_result(error: str) -> ToolResult:
    """Return an error ToolResult."""
    return ToolResult(data={"error": error}, error=True)


@callback
def _async_connected_client(entry: ZwaveJSConfigEntry) -> ZwaveClient | None:
    """Return the client of the entry when it is connected to the server."""
    if entry.state is not ConfigEntryState.LOADED:
        return None
    client = entry.runtime_data.client
    if not client.connected or client.driver is None:
        return None
    return client


def _connection_info(
    entry: ZwaveJSConfigEntry, client: ZwaveClient | None
) -> JsonObjectType:
    """Return the config entry and its server connection state."""
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "server_connection": "connected" if client else "disconnected",
        "config_entry_state": entry.state.value,
    }


def _format_node_ref(
    dev_reg: dr.DeviceRegistry,
    entry: ZwaveJSConfigEntry,
    driver: Driver,
    node: ZwaveNode,
) -> JsonObjectType:
    """Return the device ID, name and node ID of a node."""
    result: JsonObjectType = {}
    if device := dev_reg.async_get_device_by_identifier(
        get_device_id(driver, node), entry.entry_id
    ):
        result["device_id"] = device.id
        result["name"] = device.name_by_user or device.name
    result["node_id"] = node.node_id
    return result


def _format_route(
    dev_reg: dr.DeviceRegistry,
    entry: ZwaveJSConfigEntry,
    driver: Driver,
    route: RouteStatistics | None,
) -> JsonObjectType | None:
    """Return a route with its repeaters, or None when there is no route."""
    if route is None:
        return None
    result: JsonObjectType = {
        "protocol_data_rate": route.protocol_data_rate.name.lower()
    }
    with suppress(RssiErrorReceived):
        if (rssi := route.rssi) is not None:
            result["rssi"] = rssi
    repeaters: list[JsonValueType] = []
    # Read the node IDs directly, as a repeater may have been removed from
    # the network since the route was used.
    for node_id in route.data.get("repeaters", []):
        if repeater := driver.controller.nodes.get(node_id):
            repeaters.append(_format_node_ref(dev_reg, entry, driver, repeater))
        else:
            repeaters.append({"node_id": node_id})
    result["repeaters"] = repeaters
    return result


def _format_statistics(
    dev_reg: dr.DeviceRegistry,
    entry: ZwaveJSConfigEntry,
    driver: Driver,
    node: ZwaveNode,
) -> JsonObjectType:
    """Return the node statistics that explain its reachability."""
    statistics = node.statistics
    result: JsonObjectType = {
        "commands_dropped_tx": statistics.commands_dropped_tx,
        "commands_dropped_rx": statistics.commands_dropped_rx,
        "timeout_response": statistics.timeout_response,
    }
    with suppress(RssiErrorReceived):
        if (rssi := statistics.rssi) is not None:
            result["rssi"] = rssi
    if statistics.rtt is not None:
        result["rtt"] = statistics.rtt
    for key, route in (
        ("last_working_route", statistics.lwr),
        ("next_to_last_working_route", statistics.nlwr),
    ):
        if (route_result := _format_route(dev_reg, entry, driver, route)) is not None:
            result[key] = route_result
    return result


def _value(
    node: ZwaveNode,
    command_class: CommandClass,
    property_: str,
    property_key: str | None = None,
) -> JsonValueType:
    """Return the value of a root endpoint value, or None when it is unknown."""
    value = node.values.get(
        get_value_id_str(node, command_class, property_, property_key=property_key)
    )
    return value.value if value is not None else None


def _format_power(node: ZwaveNode) -> JsonObjectType:
    """Return the current power source and the battery state of a node."""
    battery: JsonObjectType = {
        key: value
        for key in ("level", "backup", "disconnected")
        if (value := _value(node, CommandClass.BATTERY, key)) is not None
    }
    mains_status = _value(
        node, CommandClass.NOTIFICATION, "Power Management", "Mains status"
    )
    # Some battery devices are always listening, so the Battery CC tells the
    # power source better than whether the node can sleep.
    has_battery = bool(battery) or any(
        cc.id == CommandClass.BATTERY for cc in node.command_classes
    )
    # The mains status tells the current source of a device that can use both.
    on_mains = (
        mains_status
        == PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED
        if mains_status in _MAINS_STATUS_STATES
        else not has_battery or battery.get("backup") is True
    )
    result: JsonObjectType = {"power_source": "mains" if on_mains else "battery"}
    if battery:
        result["battery"] = battery
    return result


def _format_node(
    hass: HomeAssistant,
    entry: ZwaveJSConfigEntry,
    client: ZwaveClient,
    node: ZwaveNode,
) -> JsonObjectType:
    """Return the status of a node."""
    driver = client.driver
    if TYPE_CHECKING:
        assert driver is not None
    dev_reg = dr.async_get(hass)
    result: JsonObjectType = {
        **_format_node_ref(dev_reg, entry, driver, node),
        "status": node.status.name.lower(),
        "interview_complete": bool(node.ready),
    }
    if node.interview_stage is not None:
        result["interview_stage"] = node.interview_stage
    if not node.ready:
        result["interview_in_progress"] = node.in_interview
    if node.last_seen is not None:
        result["last_seen"] = node.last_seen.isoformat()
    # Without a complete interview the node's values can't be trusted.
    if node.ready:
        result.update(_format_power(node))
    result["is_controller_node"] = node.is_controller_node
    result["statistics"] = _format_statistics(dev_reg, entry, driver, node)
    result["network"] = _connection_info(entry, client)
    return result


def _format_network(hass: HomeAssistant, entry: ZwaveJSConfigEntry) -> JsonObjectType:
    """Return the status of the network of a config entry."""
    client = _async_connected_client(entry)
    result = _connection_info(entry, client)
    if client is None:
        return result
    driver = client.driver
    if TYPE_CHECKING:
        assert driver is not None
        assert client.version is not None
    dev_reg = dr.async_get(hass)
    # The controller node is counted, like in the network status of the
    # Z-Wave JS websocket API.
    nodes = list(driver.controller.nodes.values())
    dead_nodes: list[JsonValueType] = []
    incomplete_interview_nodes: list[JsonValueType] = []
    for node in nodes:
        if node.status is NodeStatus.DEAD:
            dead_nodes.append(
                {**_format_node_ref(dev_reg, entry, driver, node), "status": "dead"}
            )
        if not node.ready:
            node_result: JsonObjectType = {
                **_format_node_ref(dev_reg, entry, driver, node),
                "status": node.status.name.lower(),
            }
            if node.interview_stage is not None:
                node_result["interview_stage"] = node.interview_stage
            node_result["interview_in_progress"] = node.in_interview
            incomplete_interview_nodes.append(node_result)
    result.update(
        {
            "server_version": client.version.server_version,
            "driver_version": client.version.driver_version,
            "controller_status": driver.controller.status.name.lower(),
            "node_count": len(nodes),
            "dead_count": len(dead_nodes),
            "asleep_count": sum(node.status is NodeStatus.ASLEEP for node in nodes),
            "incomplete_interview_count": len(incomplete_interview_nodes),
            "dead_nodes": dead_nodes,
            "incomplete_interview_nodes": incomplete_interview_nodes,
        }
    )
    return result


@callback
def _async_get_entries(hass: HomeAssistant) -> list[ZwaveJSConfigEntry]:
    """Return the Z-Wave JS config entries that are not disabled or ignored."""
    return hass.config_entries.async_entries(
        DOMAIN, include_ignore=False, include_disabled=False
    )


class GetNetworkStatusTool(Tool):
    """LLM Tool to get the status of the Z-Wave network or of one node."""

    name = "get_network_status"
    title = "Get Z-Wave network status"
    description = (
        "Get the status of the Z-Wave network, for example when a Z-Wave device "
        "is unavailable or does not respond. Without arguments, return for each "
        "Z-Wave network the server connection, the server and driver versions, "
        "the controller status, node counts, and the dead nodes and nodes with an "
        "incomplete interview. With a device_id, return the status of the node of "
        "that device: whether it is alive, dead, asleep or awake, its interview, "
        "when it was last seen, its power source, and its signal and route "
        "statistics. Use search__search, if available, to find the device_id. A "
        "node with an incomplete interview is not ready and needs to be "
        "re-interviewed, unless its interview is in progress."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "device_id",
                description="The ID of a Z-Wave device to get the node status of.",
            ): cv.string,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the status of the networks or of one node."""
        args = self.parameters(tool_input.tool_args)
        if "device_id" in args:
            return self._node_result(hass, args["device_id"])
        return ToolResult(
            data={
                "networks": [
                    _format_network(hass, entry) for entry in _async_get_entries(hass)
                ]
            }
        )

    @staticmethod
    def _node_result(hass: HomeAssistant, device_id: str) -> ToolResult:
        """Return the status of the node of a device."""
        device, entry = dr.async_get_device_and_config_entry_for_domain(
            hass, device_id, domain=DOMAIN
        )
        if device is None:
            return _error_result(f"Device {device_id} not found")
        if entry is None:
            return _error_result(f"Device {device_id} is not a Z-Wave device")
        # A SmartStart placeholder has no node, whether the server is connected or not.
        if get_home_and_node_id_from_device_entry(device) is None:
            return _error_result(f"Device {device_id} has no Z-Wave node")
        if (client := _async_connected_client(entry)) is None:
            return ToolResult(
                data={"device_id": device_id, "network": _connection_info(entry, None)}
            )
        try:
            node = async_get_node_from_device_id(hass, device_id)
        except ValueError:
            return _error_result(f"Device {device_id} has no Z-Wave node")
        if TYPE_CHECKING:
            assert client.driver is not None
        # A device kept after its node was replaced still resolves to the node ID,
        # which now belongs to the device of the replacement node.
        node_device = dr.async_get(hass).async_get_device_by_identifier(
            get_device_id(client.driver, node), entry.entry_id
        )
        parent_id = (
            device.parent_device_id
            if isinstance(device, dr.ChildDeviceEntry)
            else device.id
        )
        if node_device is None or node_device.id != parent_id:
            return _error_result(f"Device {device_id} has no Z-Wave node")
        return ToolResult(data=_format_node(hass, entry, client, node))


class ZwaveJSLLMAPI(API):
    """LLM API exposing the Z-Wave JS tools."""

    @override
    async def async_get_api_instance(self, llm_context: LLMContext) -> APIInstance:
        """Return the instance of the API."""
        return APIInstance(
            api=self,
            api_prompt=API_PROMPT,
            llm_context=llm_context,
            tools=[GetNetworkStatusTool()],
        )


@callback
def async_register_llm_api(hass: HomeAssistant) -> CALLBACK_TYPE:
    """Register the Z-Wave JS LLM API and return a callback to unregister it."""
    return async_register_api(
        hass,
        ZwaveJSLLMAPI(hass=hass, id=DOMAIN, name=LLM_API_NAME, requires_admin=True),
    )
