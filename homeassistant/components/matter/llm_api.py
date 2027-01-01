"""LLM API of the Matter integration."""

from typing import override

from matter_server.client.models.node import MatterNode, NetworkType
from matter_server.common.errors import MatterError
import probatio

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.llm import (
    LLMContext,
    StaticAPI,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    async_register_api,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .adapter import MatterAdapter
from .const import DOMAIN
from .helpers import get_matter, get_node_device_identifier, node_from_ha_device_id

API_PROMPT = (
    "Tools to inspect the Matter server and its nodes. As a last resort, a "
    "node can be interviewed again."
)

_READ_ONLY = ToolAnnotations(
    read_only=True, destructive=False, idempotent=True, open_world=False
)

_DEVICE_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            "device_id",
            description="The Home Assistant ID of the device, from matter__list_nodes",
        ): str,
    }
)


def _get_adapter(hass: HomeAssistant) -> MatterAdapter:
    """Return the adapter of the Matter server."""
    try:
        return get_matter(hass)
    except IndexError as err:
        raise HomeAssistantError("Matter is not loaded.") from err


def _get_node(hass: HomeAssistant, device_id: str) -> MatterNode:
    """Return the Matter node of a device."""
    if _get_adapter(hass).matter_client.server_info is None:
        raise HomeAssistantError("The Matter server is not connected.")
    if (node := node_from_ha_device_id(hass, device_id)) is None:
        raise HomeAssistantError(f"Device '{device_id}' is not a Matter device.")
    return node


class GetServerTool(Tool):
    """LLM Tool to read the state of the Matter server."""

    name = "matter__get_server"
    title = "Get Matter server"
    description = (
        "Read the state of the Matter server that Home Assistant uses: its "
        "versions, whether it has Thread and Wi-Fi credentials to add new "
        "devices, whether Bluetooth is on for adding devices, and how many "
        "nodes it has and how many of them are available. A node is one "
        "Matter device or one bridge with its devices. Use this for a first "
        "look at a Matter problem, then matter__list_nodes for the nodes."
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the server state without the fabric and the Wi-Fi name."""
        client = _get_adapter(hass).matter_client
        if (info := client.server_info) is None:
            raise HomeAssistantError("The Matter server is not connected.")
        nodes = client.get_nodes()
        available = sum(node.available for node in nodes)
        return ToolResult(
            data={
                "sdk_version": info.sdk_version,
                "schema_version": info.schema_version,
                "min_supported_schema_version": info.min_supported_schema_version,
                "thread_credentials_set": info.thread_credentials_set,
                "wifi_credentials_set": info.wifi_credentials_set,
                "bluetooth_enabled": info.bluetooth_enabled,
                "nodes": {
                    "total": len(nodes),
                    "available": available,
                    "unavailable": len(nodes) - available,
                },
            }
        )


class ListNodesTool(Tool):
    """LLM Tool to list the Matter nodes."""

    name = "matter__list_nodes"
    title = "List Matter nodes"
    description = (
        "List the nodes of the Matter server with their availability, "
        "sorted by name. A node is one Matter device, or one bridge with "
        "the devices behind it. Use this to find Matter devices that are "
        "unavailable. 'node_id' is the address of the node in Matter and "
        "'device_id' its device in Home Assistant. 'last_interview' is the "
        "last time the Matter server read the full description of the "
        "node. Set 'unavailable_only' to list only the nodes that are not "
        "available. Use matter__get_node for the network details of one "
        "node."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "unavailable_only",
                description="Only list the nodes that are not available",
            ): bool,
        }
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the nodes with their Home Assistant device."""
        args = self.parameters(tool_input.tool_args)
        unavailable_only = args.get("unavailable_only", False)
        adapter = _get_adapter(hass)
        client = adapter.matter_client
        if (info := client.server_info) is None:
            raise HomeAssistantError("The Matter server is not connected.")
        device_registry = dr.async_get(hass)

        nodes: list[JsonObjectType] = []
        for node in client.get_nodes():
            if node.available and unavailable_only:
                continue
            device = device_registry.async_get_device_by_identifier(
                get_node_device_identifier(info, node.node_id),
                adapter.config_entry.entry_id,
            )
            nodes.append(
                {
                    "node_id": node.node_id,
                    "device_id": device.id if device else None,
                    "name": (device.name_by_user or device.name if device else None)
                    or node.name,
                    "area_id": device.area_id if device else None,
                    "available": node.available,
                    "bridge": node.node_data.is_bridge,
                    "last_interview": node.node_data.last_interview.isoformat(),
                }
            )
        nodes.sort(key=lambda node: (str(node["name"]).casefold(), node["node_id"]))
        return ToolResult(data={"nodes": list[JsonValueType](nodes)})


class GetNodeTool(Tool):
    """LLM Tool to read the network details of one Matter node."""

    name = "matter__get_node"
    title = "Get Matter node"
    description = (
        "Read the network details of one Matter node, by the 'device_id' of "
        "its device from matter__list_nodes: whether it is available, its "
        "network type (thread, wifi or ethernet), its node type, its IP "
        "addresses and MAC address, and the fabrics it is on. A fabric is "
        "one controller that the device is added to, such as Home Assistant "
        "or the app of a phone maker. 'thread_network_name' is set for a "
        "Thread device. A 'sleepy_end_device' is a battery device that "
        "answers slowly. Use matter__ping_node to check whether the node "
        "answers."
    )
    parameters = _DEVICE_SCHEMA
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the diagnostics of the node without the fabric IDs."""
        args = self.parameters(tool_input.tool_args)
        node = _get_node(hass, args["device_id"])
        try:
            result = await _get_adapter(hass).matter_client.node_diagnostics(
                node_id=node.node_id
            )
        except MatterError as err:
            raise HomeAssistantError(
                f"The Matter server could not read node {node.node_id}: {err}"
            ) from err

        return ToolResult(
            data={
                "node_id": result.node_id,
                "available": result.available,
                "network_type": result.network_type.value,
                "node_type": result.node_type.value,
                "thread_network_name": result.network_name
                if result.network_type is NetworkType.THREAD
                else None,
                "ip_addresses": list[JsonValueType](result.ip_adresses),
                "mac_address": result.mac_address,
                "fabrics": [
                    {
                        "fabric_index": fabric.fabric_index,
                        "vendor_id": fabric.vendor_id,
                        "vendor_name": fabric.vendor_name,
                        "label": fabric.fabric_label,
                        "current": fabric.fabric_index == result.active_fabric_index,
                    }
                    for fabric in result.active_fabrics
                ],
            }
        )


class PingNodeTool(Tool):
    """LLM Tool to ping one Matter node."""

    name = "matter__ping_node"
    title = "Ping Matter node"
    description = (
        "Ping one Matter node on each of its known IP addresses, by the "
        "'device_id' of its device from matter__list_nodes. Use this to "
        "check whether a device that is unavailable or slow is reachable on "
        "the network. A battery device can miss a ping and still be fine. "
        "The ping changes nothing on the device."
    )
    parameters = _DEVICE_SCHEMA
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return which addresses of the node answered."""
        args = self.parameters(tool_input.tool_args)
        node = _get_node(hass, args["device_id"])
        try:
            result = await _get_adapter(hass).matter_client.ping_node(
                node_id=node.node_id
            )
        except MatterError as err:
            raise HomeAssistantError(
                f"The Matter server could not ping node {node.node_id}: {err}"
            ) from err

        return ToolResult(
            data={
                "node_id": node.node_id,
                "reachable": any(result.values()),
                "addresses": [
                    {"ip_address": address, "reachable": reachable}
                    for address, reachable in result.items()
                ],
            }
        )


class InterviewNodeTool(Tool):
    """LLM Tool to interview one Matter node again."""

    name = "matter__interview_node"
    title = "Interview Matter node"
    description = (
        "Interview one Matter node again, by the 'device_id' of its device "
        "from matter__list_nodes. The Matter server reads the full "
        "description of the node again: its endpoints, clusters and "
        "attributes. This is a last resort. The Matter server keeps the data "
        "of a node up to date by itself, also after a restart or a firmware "
        "update of the device, so do not use this to refresh values. An "
        "interview causes network traffic and uses the battery of a battery "
        "device. Use it only when a device still misses entities after the "
        "other checks found no cause, and the user agrees. The "
        "device stays on the network, but Home Assistant removes the "
        "entities that the node no longer supports. The node must "
        "be available: a battery device must be awake, so ask the user to "
        "press a button on it right before the call."
    )
    parameters = _DEVICE_SCHEMA
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Interview the node."""
        args = self.parameters(tool_input.tool_args)
        node = _get_node(hass, args["device_id"])
        try:
            await _get_adapter(hass).matter_client.interview_node(node_id=node.node_id)
        except MatterError as err:
            raise HomeAssistantError(
                f"The Matter server could not interview node {node.node_id}: {err}"
            ) from err

        return ToolResult(data={"node_id": node.node_id, "interviewed": True})


@callback
def async_register_llm_api(hass: HomeAssistant) -> None:
    """Register the Matter LLM API."""
    async_register_api(
        hass,
        StaticAPI(
            hass=hass,
            id=DOMAIN,
            name="Matter",
            requires_admin=True,
            api_prompt=API_PROMPT,
            tools=[
                GetServerTool(),
                ListNodesTool(),
                GetNodeTool(),
                PingNodeTool(),
                InterviewNodeTool(),
            ],
        ),
    )
