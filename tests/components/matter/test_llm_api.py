"""Tests for the Matter LLM API."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from matter_server.client.models.node import (
    MatterFabricData,
    NetworkType,
    NodeDiagnostics,
    NodeType,
)
from matter_server.common.errors import NodeNotResolving
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.matter.const import DOMAIN
from homeassistant.components.matter.helpers import get_node_device_identifier
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.setup import async_setup_component

from .common import _setup_integration_with_nodes, create_node_from_fixture

GET_SERVER_TOOL = "matter__get_server"
LIST_NODES_TOOL = "matter__list_nodes"
GET_NODE_TOOL = "matter__get_node"
PING_NODE_TOOL = "matter__ping_node"
INTERVIEW_NODE_TOOL = "matter__interview_node"

NODE_ID_LIGHT = 30
NODE_ID_PLUG = 61


@pytest.fixture
async def matter_nodes(hass: HomeAssistant, matter_client: MagicMock) -> None:
    """Set up Matter with an available light and an unavailable plug."""
    light = create_node_from_fixture("mock_onoff_light")
    plug = create_node_from_fixture("eve_energy_plug")
    plug.node_data.available = False
    await _setup_integration_with_nodes(hass, matter_client, [plug, light])


def _device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    node_id: int,
) -> str:
    """Return the device registry ID of a node."""
    device = device_registry.async_get_device_by_identifier(
        get_node_device_identifier(matter_client.server_info, node_id),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert device is not None
    return device.id


async def _async_get_api(
    hass: HomeAssistant, user: MockUser, api_id: str = DOMAIN
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    name: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Call a tool of the Matter API."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


@pytest.mark.usefixtures("matter_nodes")
async def test_api(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test the API has the tools, and only for admin users."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "Matter"
    tools = llm_api.tools
    read_only = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    assert {tool.name: tool.annotations for tool in tools} == {
        GET_SERVER_TOOL: read_only,
        LIST_NODES_TOOL: read_only,
        GET_NODE_TOOL: read_only,
        PING_NODE_TOOL: read_only,
        INTERVIEW_NODE_TOOL: llm.ToolAnnotations(
            read_only=False, destructive=True, idempotent=True, open_world=False
        ),
    }

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


@pytest.mark.usefixtures("matter_nodes")
async def test_not_in_home_assistant_api(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tools are not in the Home Assistant API."""
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


@pytest.mark.usefixtures("matter_nodes")
async def test_get_server(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    matter_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the server state has the counts, and no fabric or Wi-Fi name."""
    matter_client.server_info.wifi_ssid = "SuperCoolWiFi"

    result = await _async_call_tool(hass, hass_admin_user, GET_SERVER_TOOL)

    assert result == snapshot
    assert result["nodes"] == {"total": 2, "available": 1, "unavailable": 1}
    assert "fabric" not in str(result)
    assert "SuperCoolWiFi" not in str(result)


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            {},
            [("Eve Energy Plug", False), ("Mock OnOff Light", True)],
            id="all",
        ),
        pytest.param(
            {"unavailable_only": False},
            [("Eve Energy Plug", False), ("Mock OnOff Light", True)],
            id="not_unavailable_only",
        ),
        pytest.param(
            {"unavailable_only": True},
            [("Eve Energy Plug", False)],
            id="unavailable_only",
        ),
    ],
)
async def test_list_nodes(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    expected: list[tuple[str, bool]],
) -> None:
    """Test the nodes are listed by name with their availability."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_NODES_TOOL, args)

    assert [(node["name"], node["available"]) for node in result["nodes"]] == expected


@pytest.mark.usefixtures("matter_nodes")
async def test_list_nodes_fields(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a node has the name that the user gave its device."""
    device_id = _device_id(hass, device_registry, matter_client, NODE_ID_LIGHT)
    device_registry.async_update_device(device_id, name_by_user="Desk lamp")

    result = await _async_call_tool(hass, hass_admin_user, LIST_NODES_TOOL)

    light = result["nodes"][0]
    assert light.pop("device_id") == device_id
    assert light == snapshot


@pytest.mark.usefixtures("matter_nodes")
async def test_list_nodes_without_device(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test a node without a device has the name of the node."""
    device_registry.async_remove_device(
        _device_id(hass, device_registry, matter_client, NODE_ID_LIGHT)
    )

    result = await _async_call_tool(hass, hass_admin_user, LIST_NODES_TOOL)

    assert [
        (node["node_id"], node["device_id"], node["name"]) for node in result["nodes"]
    ][1] == (NODE_ID_LIGHT, None, "Mock OnOff Light")


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize(
    ("network_type", "network_name"),
    [
        pytest.param(NetworkType.THREAD, "MyHome", id="thread"),
        pytest.param(NetworkType.WIFI, "SuperCoolWiFi", id="wifi"),
    ],
)
async def test_get_node(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    snapshot: SnapshotAssertion,
    network_type: NetworkType,
    network_name: str,
) -> None:
    """Test the network details have no fabric ID and no Wi-Fi name."""
    matter_client.node_diagnostics = AsyncMock(
        return_value=NodeDiagnostics(
            node_id=NODE_ID_LIGHT,
            network_type=network_type,
            node_type=NodeType.END_DEVICE,
            network_name=network_name,
            ip_adresses=["192.168.1.1", "fe80::260:97ff:fe02:6ea5"],
            mac_address="00:11:22:33:44:55",
            available=True,
            active_fabrics=[
                MatterFabricData(987654321, 4939, 1, vendor_name="Nabu Casa"),
                MatterFabricData(123456789, 4937, 2, "Phone", "Example"),
            ],
            active_fabric_index=1,
        )
    )

    result = await _async_call_tool(
        hass,
        hass_admin_user,
        GET_NODE_TOOL,
        {"device_id": _device_id(hass, device_registry, matter_client, NODE_ID_LIGHT)},
    )

    assert matter_client.node_diagnostics.mock_calls[0].kwargs == {
        "node_id": NODE_ID_LIGHT
    }
    assert result == snapshot
    assert "987654321" not in str(result)
    assert "SuperCoolWiFi" not in str(result)


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize(
    ("ping_result", "reachable"),
    [
        pytest.param(
            {"192.168.1.1": False, "fe80::260:97ff:fe02:6ea5": True}, True, id="one"
        ),
        pytest.param({"192.168.1.1": False}, False, id="none"),
        pytest.param({}, False, id="no_address"),
    ],
)
async def test_ping_node(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    ping_result: dict[str, bool],
    reachable: bool,
) -> None:
    """Test a ping returns which addresses answered."""
    matter_client.ping_node = AsyncMock(return_value=ping_result)

    result = await _async_call_tool(
        hass,
        hass_admin_user,
        PING_NODE_TOOL,
        {"device_id": _device_id(hass, device_registry, matter_client, NODE_ID_PLUG)},
    )

    assert matter_client.ping_node.mock_calls[0].kwargs == {"node_id": NODE_ID_PLUG}
    assert result == {
        "node_id": NODE_ID_PLUG,
        "reachable": reachable,
        "addresses": [
            {"ip_address": address, "reachable": answered}
            for address, answered in ping_result.items()
        ],
    }


@pytest.mark.usefixtures("matter_nodes")
async def test_interview_node(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the node of the device is interviewed."""
    result = await _async_call_tool(
        hass,
        hass_admin_user,
        INTERVIEW_NODE_TOOL,
        {"device_id": _device_id(hass, device_registry, matter_client, NODE_ID_PLUG)},
    )

    matter_client.interview_node.assert_called_once_with(node_id=NODE_ID_PLUG)
    assert result == {"node_id": NODE_ID_PLUG, "interviewed": True}


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize(
    ("tool", "method"),
    [
        (GET_NODE_TOOL, "node_diagnostics"),
        (PING_NODE_TOOL, "ping_node"),
        (INTERVIEW_NODE_TOOL, "interview_node"),
    ],
)
async def test_server_error(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    tool: str,
    method: str,
) -> None:
    """Test an error of the Matter server."""
    setattr(
        matter_client,
        method,
        AsyncMock(side_effect=NodeNotResolving("Unable to resolve node")),
    )

    with pytest.raises(HomeAssistantError, match="Unable to resolve node"):
        await _async_call_tool(
            hass,
            hass_admin_user,
            tool,
            {
                "device_id": _device_id(
                    hass, device_registry, matter_client, NODE_ID_LIGHT
                )
            },
        )


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize("tool", [GET_NODE_TOOL, PING_NODE_TOOL, INTERVIEW_NODE_TOOL])
async def test_unknown_device(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    tool: str,
) -> None:
    """Test a device that does not exist and a device that is not a Matter node."""
    with pytest.raises(HomeAssistantError, match="Invalid device ID"):
        await _async_call_tool(hass, hass_admin_user, tool, {"device_id": "unknown"})

    other = device_registry.async_get_or_create(
        config_entry_id=hass.config_entries.async_entries(DOMAIN)[0].entry_id,
        identifiers={("other", "device")},
    )
    with pytest.raises(HomeAssistantError, match="is not a Matter device"):
        await _async_call_tool(hass, hass_admin_user, tool, {"device_id": other.id})

    assert not matter_client.interview_node.mock_calls


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize("tool", [GET_SERVER_TOOL, LIST_NODES_TOOL])
async def test_server_not_connected(
    hass: HomeAssistant, hass_admin_user: MockUser, matter_client: MagicMock, tool: str
) -> None:
    """Test the tools without the information of the server."""
    matter_client.server_info = None

    with pytest.raises(HomeAssistantError, match="not connected"):
        await _async_call_tool(hass, hass_admin_user, tool)


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize("tool", [GET_NODE_TOOL, PING_NODE_TOOL, INTERVIEW_NODE_TOOL])
async def test_node_server_not_connected(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    tool: str,
) -> None:
    """Test the node tools without the information of the server."""
    device_id = _device_id(hass, device_registry, matter_client, NODE_ID_LIGHT)
    matter_client.server_info = None

    with pytest.raises(HomeAssistantError, match="not connected"):
        await _async_call_tool(hass, hass_admin_user, tool, {"device_id": device_id})


@pytest.mark.usefixtures("matter_nodes")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (GET_SERVER_TOOL, {}),
        (LIST_NODES_TOOL, {}),
        (GET_NODE_TOOL, {"device_id": "unknown"}),
        (PING_NODE_TOOL, {"device_id": "unknown"}),
        (INTERVIEW_NODE_TOOL, {"device_id": "unknown"}),
    ],
)
async def test_not_loaded(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, str]
) -> None:
    """Test the tools after the Matter config entry is unloaded."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)

    with pytest.raises(HomeAssistantError, match="not loaded"):
        await _async_call_tool(hass, hass_admin_user, tool, args)
