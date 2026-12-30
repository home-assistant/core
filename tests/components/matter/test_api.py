"""Test the api module."""

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from matter_server.client.exceptions import ServerVersionTooOld
from matter_server.client.models.node import (
    MatterFabricData,
    MatterNode,
    NetworkType,
    NodeDiagnostics,
    NodeType,
)
from matter_server.common.errors import InvalidCommand, NodeCommissionFailed
from matter_server.common.helpers.util import dataclass_to_dict
from matter_server.common.models import (
    APICommand,
    CommissioningParameters,
    EventType,
    MatterNodeData,
    NetworkTopology,
    NetworkTopologyConnection,
    NetworkTopologyNode,
    TopologyDirectionInfo,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.matter.api import (
    DEVICE_ID,
    ERROR_NODE_NOT_FOUND,
    ID,
    TYPE,
)
from homeassistant.components.matter.const import DOMAIN
from homeassistant.components.matter.helpers import get_node_device_identifier
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .common import create_node_from_fixture


@pytest.mark.parametrize(
    ("command", "client_method", "expected_call", "error", "error_code"),
    [
        pytest.param(
            {TYPE: "matter/commission", "code": "12345678"},
            "commission_with_code",
            call("12345678", network_only=True),
            InvalidCommand("test_id", "9", "Failed to commission"),
            "9",
            id="commission",
        ),
        pytest.param(
            {TYPE: "matter/commission", "code": "12345678", "network_only": False},
            "commission_with_code",
            call("12345678", network_only=False),
            InvalidCommand("test_id", "9", "Failed to commission"),
            "9",
            id="commission_not_network_only",
        ),
        pytest.param(
            {TYPE: "matter/commission_on_network", "pin": 1234},
            "commission_on_network",
            call(1234, ip_addr=None),
            NodeCommissionFailed("test_id", "1", "Failed to commission on network"),
            "1",
            id="commission_on_network",
        ),
        pytest.param(
            {TYPE: "matter/commission_on_network", "pin": 1234, "ip_addr": "1.2.3.4"},
            "commission_on_network",
            call(1234, ip_addr="1.2.3.4"),
            NodeCommissionFailed("test_id", "1", "Failed to commission on network"),
            "1",
            id="commission_on_network_ip_addr",
        ),
    ],
)
@pytest.mark.usefixtures("integration")
async def test_commission_failed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    command: dict[str, Any],
    client_method: str,
    expected_call: Any,
    error: Exception,
    error_code: str,
) -> None:
    """Test the commission commands report a failed commissioning."""
    ws_client = await hass_ws_client(hass)
    client_method_mock = getattr(matter_client, client_method)
    client_method_mock.side_effect = error

    await ws_client.send_json({ID: 1, **command})
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == error_code
    assert client_method_mock.call_args_list == [expected_call]


COMMISSION_COMMANDS = pytest.mark.parametrize(
    ("command", "client_method"),
    [
        pytest.param(
            {TYPE: "matter/commission", "code": "12345678"},
            "commission_with_code",
            id="commission",
        ),
        pytest.param(
            {TYPE: "matter/commission_on_network", "pin": 1234},
            "commission_on_network",
            id="commission_on_network",
        ),
    ],
)


@COMMISSION_COMMANDS
@pytest.mark.parametrize(
    "node_fixture",
    ["mock_onoff_light", "mock_composed_bridge", "eve_energy_20ecn4101"],
)
async def test_commission_returns_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    matter_node: MatterNode,
    command: dict[str, Any],
    client_method: str,
) -> None:
    """Test the commission commands return the device of the node."""
    ws_client = await hass_ws_client(hass)
    getattr(matter_client, client_method).return_value = matter_node.node_data
    device = device_registry.async_get_device_by_identifier(
        get_node_device_identifier(matter_client.server_info, matter_node.node_id),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert device is not None

    await ws_client.send_json({ID: 1, **command})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"node_id": matter_node.node_id, "device_id": device.id}


@COMMISSION_COMMANDS
async def test_commission_waits_for_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    integration: MockConfigEntry,
    command: dict[str, Any],
    client_method: str,
) -> None:
    """Test the commission commands wait for a node added after the reply."""
    ws_client = await hass_ws_client(hass)
    node = create_node_from_fixture("mock_onoff_light")
    matter_client.get_node.return_value = node
    unrelated_entry = MockConfigEntry(domain="test")
    unrelated_entry.add_to_hass(hass)

    @callback
    def node_added() -> None:
        """Signal the node added event."""
        for sub in matter_client.subscribe_events.call_args_list:
            if sub.kwargs.get("event_filter") == EventType.NODE_ADDED:
                sub.kwargs["callback"](EventType.NODE_ADDED, node)

    @callback
    def unrelated_device_added() -> None:
        """Create an unrelated device, the node is added once that is handled."""
        device_registry.async_get_or_create(
            config_entry_id=unrelated_entry.entry_id,
            identifiers={("test", "unrelated")},
        )
        hass.loop.call_soon(node_added)

    async def commission(*args: Any, **kwargs: Any) -> MatterNodeData:
        """Return the node before its node added event is handled."""
        hass.loop.call_soon(unrelated_device_added)
        return node.node_data

    getattr(matter_client, client_method).side_effect = commission

    await ws_client.send_json({ID: 1, **command})
    msg = await ws_client.receive_json()

    device = device_registry.async_get_device_by_identifier(
        get_node_device_identifier(matter_client.server_info, node.node_id),
        integration.entry_id,
    )
    assert device is not None
    assert msg["success"]
    assert msg["result"] == {"node_id": node.node_id, "device_id": device.id}


@COMMISSION_COMMANDS
@pytest.mark.usefixtures("integration")
async def test_commission_device_not_created(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    command: dict[str, Any],
    client_method: str,
) -> None:
    """Test the commission commands succeed when no device shows up."""
    ws_client = await hass_ws_client(hass)
    node = create_node_from_fixture("mock_onoff_light")
    getattr(matter_client, client_method).return_value = node.node_data

    with patch("homeassistant.components.matter.api.COMMISSIONED_DEVICE_TIMEOUT", 0):
        await ws_client.send_json({ID: 1, **command})
        msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"node_id": node.node_id, "device_id": None}
    assert f"No device found for commissioned Matter node {node.node_id}" in caplog.text


async def test_set_thread_dataset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    integration: MockConfigEntry,
) -> None:
    """Test the set thread dataset command."""
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json(
        {
            ID: 1,
            TYPE: "matter/set_thread",
            "thread_operation_dataset": "test_dataset",
        }
    )
    msg = await ws_client.receive_json()

    assert msg["success"]
    matter_client.set_thread_operational_dataset.assert_called_once_with("test_dataset")

    matter_client.set_thread_operational_dataset.reset_mock()
    matter_client.set_thread_operational_dataset.side_effect = NodeCommissionFailed(
        "test_id", "1", "Failed to commission"
    )

    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/set_thread",
            "thread_operation_dataset": "test_dataset",
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "1"
    matter_client.set_thread_operational_dataset.assert_called_once_with("test_dataset")


async def test_set_wifi_credentials(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    integration: MockConfigEntry,
) -> None:
    """Test the set WiFi credentials command."""
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json(
        {
            ID: 1,
            TYPE: "matter/set_wifi_credentials",
            "network_name": "test_network",
            "password": "test_password",
        }
    )
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert matter_client.set_wifi_credentials.call_count == 1
    assert matter_client.set_wifi_credentials.call_args == call(
        ssid="test_network", credentials="test_password"
    )

    matter_client.set_wifi_credentials.reset_mock()
    matter_client.set_wifi_credentials.side_effect = NodeCommissionFailed(
        "test_id", "1", "Failed to commission on network"
    )

    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/set_wifi_credentials",
            "network_name": "test_network",
            "password": "test_password",
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "1"
    assert matter_client.set_wifi_credentials.call_count == 1
    assert matter_client.set_wifi_credentials.call_args == call(
        ssid="test_network", credentials="test_password"
    )


@pytest.mark.usefixtures("matter_node")
# setup (mock) integration with a random node fixture
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_node_diagnostics(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the node diagnostics command."""
    # get the device registry entry for the mocked node
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    # create a mock NodeDiagnostics
    mock_diagnostics = NodeDiagnostics(
        node_id=1,
        network_type=NetworkType.WIFI,
        node_type=NodeType.END_DEVICE,
        network_name="SuperCoolWiFi",
        ip_adresses=["192.168.1.1", "fe80::260:97ff:fe02:6ea5"],
        mac_address="00:11:22:33:44:55",
        available=True,
        active_fabrics=[MatterFabricData(2, 4939, 1, vendor_name="Nabu Casa")],
        active_fabric_index=0,
    )
    matter_client.node_diagnostics = AsyncMock(return_value=mock_diagnostics)

    # issue command on the ws api
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {
            ID: 1,
            TYPE: "matter/node_diagnostics",
            DEVICE_ID: entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["type"] == "result"
    diag_res = dataclass_to_dict(mock_diagnostics)
    # dataclass to dict allows enums which are converted to string when serializing
    diag_res["network_type"] = diag_res["network_type"].value
    diag_res["node_type"] = diag_res["node_type"].value
    assert msg["result"] == diag_res

    # repeat test with a device id that does not have a node attached
    new_entry = device_registry.async_get_or_create(
        config_entry_id=entry.config_entry_id,
        identifiers={(DOMAIN, "MatterNodeDevice")},
    )
    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/node_diagnostics",
            DEVICE_ID: new_entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERROR_NODE_NOT_FOUND


@pytest.mark.usefixtures("matter_node")
# setup (mock) integration with a random node fixture
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_ping_node(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the ping_node command."""
    # get the device registry entry for the mocked node
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    # create a mocked ping result
    ping_result = {"192.168.1.1": False, "fe80::260:97ff:fe02:6ea5": True}
    matter_client.ping_node = AsyncMock(return_value=ping_result)

    # issue command on the ws api
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {
            ID: 1,
            TYPE: "matter/ping_node",
            DEVICE_ID: entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["type"] == "result"
    assert msg["result"] == ping_result

    # repeat test with a device id that does not have a node attached
    new_entry = device_registry.async_get_or_create(
        config_entry_id=entry.config_entry_id,
        identifiers={(DOMAIN, "MatterNodeDevice")},
    )
    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/ping_node",
            DEVICE_ID: new_entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERROR_NODE_NOT_FOUND


@pytest.mark.usefixtures("matter_node")
# setup (mock) integration with a random node fixture
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_open_commissioning_window(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the open_commissioning_window command."""
    # get the device registry entry for the mocked node
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    # create mocked CommissioningParameters
    commissioning_parameters = CommissioningParameters(
        setup_pin_code=51590642,
        setup_manual_code="36296231484",
        setup_qr_code="MT:00000CQM008-WE3G310",
    )
    matter_client.open_commissioning_window = AsyncMock(
        return_value=commissioning_parameters
    )

    # issue command on the ws api
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {
            ID: 1,
            TYPE: "matter/open_commissioning_window",
            DEVICE_ID: entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["type"] == "result"
    assert msg["result"] == dataclass_to_dict(commissioning_parameters)

    # repeat test with a device id that does not have a node attached
    new_entry = device_registry.async_get_or_create(
        config_entry_id=entry.config_entry_id,
        identifiers={(DOMAIN, "MatterNodeDevice")},
    )
    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/open_commissioning_window",
            DEVICE_ID: new_entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERROR_NODE_NOT_FOUND


@pytest.mark.usefixtures("matter_node")
# setup (mock) integration with a random node fixture
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_remove_matter_fabric(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the remove_matter_fabric command."""
    # get the device registry entry for the mocked node
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    # issue command on the ws api
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {
            ID: 1,
            TYPE: "matter/remove_matter_fabric",
            DEVICE_ID: entry.id,
            "fabric_index": 3,
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]
    matter_client.remove_matter_fabric.assert_called_once_with(30, 3)

    # repeat test with a device id that does not have a node attached
    new_entry = device_registry.async_get_or_create(
        config_entry_id=entry.config_entry_id,
        identifiers={(DOMAIN, "MatterNodeDevice")},
    )
    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/remove_matter_fabric",
            DEVICE_ID: new_entry.id,
            "fabric_index": 3,
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERROR_NODE_NOT_FOUND


@pytest.mark.usefixtures("matter_node")
# setup (mock) integration with a random node fixture
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_interview_node(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the interview_node command."""
    # get the device registry entry for the mocked node
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None
    # issue command on the ws api
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {ID: 1, TYPE: "matter/interview_node", DEVICE_ID: entry.id}
    )
    msg = await ws_client.receive_json()
    assert msg["success"]
    matter_client.interview_node.assert_called_once_with(30)

    # repeat test with a device id that does not have a node attached
    new_entry = device_registry.async_get_or_create(
        config_entry_id=entry.config_entry_id,
        identifiers={(DOMAIN, "MatterNodeDevice")},
    )
    await ws_client.send_json(
        {
            ID: 2,
            TYPE: "matter/interview_node",
            DEVICE_ID: new_entry.id,
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERROR_NODE_NOT_FOUND


@pytest.mark.parametrize(
    ("vendor_names", "vendor_name"),
    [
        pytest.param({"4476": "IKEA of Sweden"}, "IKEA of Sweden", id="known"),
        pytest.param({}, None, id="unknown"),
    ],
)
@pytest.mark.usefixtures("integration")
async def test_vendor_name(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    vendor_names: dict[str, str],
    vendor_name: str | None,
) -> None:
    """Test the vendor_name command."""
    matter_client.send_command = AsyncMock(return_value=vendor_names)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: "matter/vendor_name", "vendor_id": 4476})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"vendor_name": vendor_name}
    matter_client.send_command.assert_called_once_with(
        APICommand.GET_VENDOR_NAMES, filter_vendors=[4476]
    )


@pytest.mark.usefixtures("integration")
async def test_vendor_name_unspecified(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
) -> None:
    """Test the vendor_name command returns no name for the unspecified vendor ID."""
    matter_client.send_command = AsyncMock(return_value={"0": "[Matter Standard]"})

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: "matter/vendor_name", "vendor_id": 0})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"vendor_name": None}
    matter_client.send_command.assert_not_called()


@pytest.mark.usefixtures("integration")
async def test_vendor_name_failed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
) -> None:
    """Test the vendor_name command when the Matter server returns an error."""
    matter_client.send_command = AsyncMock(
        side_effect=InvalidCommand("test_id", "9", "Failed to get vendor names")
    )

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: "matter/vendor_name", "vendor_id": 4476})
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "9"


@pytest.mark.usefixtures("integration")
async def test_vendor_name_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    matter_client: MagicMock,
) -> None:
    """Test the vendor_name command is only available to admin users."""
    matter_client.send_command = AsyncMock()

    ws_client = await hass_ws_client(hass, hass_read_only_access_token)
    await ws_client.send_json({ID: 1, TYPE: "matter/vendor_name", "vendor_id": 4476})
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"
    matter_client.send_command.assert_not_called()


def _mock_topology() -> NetworkTopology:
    """Return a mock topology with a known node, an unknown node and a border router."""
    return NetworkTopology(
        collected_at=1767888000000,
        nodes=[
            NetworkTopologyNode(
                id="30",
                kind="matter",
                network_type="thread",
                node_id=30,
                role="router",
                available=True,
            ),
            NetworkTopologyNode(
                id="99",
                kind="matter",
                network_type="thread",
                node_id=99,
                role="end_device",
                available=True,
            ),
            NetworkTopologyNode(
                id="br_1122AABBCC334455",
                kind="border_router",
                network_type="thread",
                role="router",
                ext_address="1122AABBCC334455",
                vendor_name="Apple",
            ),
        ],
        connections=[
            NetworkTopologyConnection(
                source="30",
                target="br_1122AABBCC334455",
                network="thread",
                strength="strong",
                source_to_target=TopologyDirectionInfo(strength="strong", lqi=3),
            ),
        ],
    )


def _expected_topology(
    topology: NetworkTopology, ha_device_ids: list[str | None]
) -> dict:
    """Return the expected ws payload for the given topology."""
    expected = dataclass_to_dict(topology)
    for node, ha_device_id in zip(expected["nodes"], ha_device_ids, strict=True):
        node["ha_device_id"] = ha_device_id
    return expected


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_network_topology(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the network_topology command."""
    matter_client.server_info.schema_version = 13
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    topology = _mock_topology()
    matter_client.get_network_topology = AsyncMock(return_value=topology)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: "matter/network_topology"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    # node 30 maps to the registry device, node 99 and the border router do not
    assert msg["result"] == _expected_topology(topology, [entry.id, None, None])
    matter_client.get_network_topology.assert_called_once_with(refresh=False)

    matter_client.get_network_topology.reset_mock()
    await ws_client.send_json({ID: 2, TYPE: "matter/network_topology", "refresh": True})
    msg = await ws_client.receive_json()

    assert msg["success"]
    matter_client.get_network_topology.assert_called_once_with(refresh=True)


@pytest.mark.parametrize(
    "command", ["matter/network_topology", "matter/subscribe_network_topology"]
)
@pytest.mark.usefixtures("integration")
async def test_network_topology_not_supported(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    command: str,
) -> None:
    """Test the topology commands against a server without topology support."""
    # the conftest default schema version (1) predates network topology
    matter_client.get_network_topology = AsyncMock()

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: command})
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "not_supported"
    matter_client.get_network_topology.assert_not_called()

    # a version mismatch raised by the client also maps to not_supported
    matter_client.server_info.schema_version = 13
    matter_client.get_network_topology.side_effect = ServerVersionTooOld(
        "Command not available due to too old server version"
    )
    await ws_client.send_json({ID: 2, TYPE: command})
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "not_supported"


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["mock_onoff_light"])
async def test_subscribe_network_topology(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test the subscribe_network_topology command."""
    matter_client.server_info.schema_version = 13
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    topology = _mock_topology()

    subscription_callback: Callable[[EventType, NetworkTopology], None] | None = None
    unsubscribe = MagicMock()

    def capture_subscription(
        callback: Callable[[EventType, NetworkTopology], None],
        event_filter: EventType | None = None,
        node_filter: int | None = None,
        attr_path_filter: str | None = None,
    ) -> MagicMock:
        nonlocal subscription_callback
        assert event_filter is EventType.NETWORK_TOPOLOGY_UPDATED
        subscription_callback = callback
        return unsubscribe

    matter_client.subscribe_events.side_effect = capture_subscription

    during_fetch = _mock_topology()
    during_fetch.collected_at = 1767888030000

    async def fetch_topology() -> NetworkTopology:
        # an update arriving while the initial fetch is in flight is buffered
        assert subscription_callback is not None
        subscription_callback(EventType.NETWORK_TOPOLOGY_UPDATED, during_fetch)
        return topology

    matter_client.get_network_topology = AsyncMock(side_effect=fetch_topology)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: "matter/subscribe_network_topology"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    matter_client.get_network_topology.assert_called_once_with()
    assert subscription_callback is not None

    # the initial snapshot is pushed as the first event
    msg = await ws_client.receive_json()
    assert msg["type"] == "event"
    assert msg["event"] == _expected_topology(topology, [entry.id, None, None])

    # the update buffered during the fetch is flushed right after
    msg = await ws_client.receive_json()
    assert msg["type"] == "event"
    assert msg["event"] == _expected_topology(during_fetch, [entry.id, None, None])

    # a topology update from the server is forwarded to the subscription
    updated = _mock_topology()
    updated.collected_at = 1767888060000
    updated.nodes = topology.nodes[:1]
    updated.connections = []
    subscription_callback(EventType.NETWORK_TOPOLOGY_UPDATED, updated)
    msg = await ws_client.receive_json()

    assert msg["type"] == "event"
    assert msg["event"] == _expected_topology(updated, [entry.id])

    await ws_client.send_json({ID: 2, TYPE: "unsubscribe_events", "subscription": 1})
    msg = await ws_client.receive_json()

    assert msg["success"]
    unsubscribe.assert_called_once_with()


@pytest.mark.usefixtures("integration")
async def test_subscribe_network_topology_fetch_failure(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
) -> None:
    """Test the event subscription is cleaned up when the initial fetch fails."""
    matter_client.server_info.schema_version = 13
    unsubscribe = MagicMock()

    def capture_subscription(
        callback: Callable[[EventType, NetworkTopology], None],
        event_filter: EventType | None = None,
        node_filter: int | None = None,
        attr_path_filter: str | None = None,
    ) -> MagicMock:
        return unsubscribe

    matter_client.subscribe_events.side_effect = capture_subscription
    matter_client.get_network_topology = AsyncMock(
        side_effect=ServerVersionTooOld("Command not available")
    )

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json({ID: 1, TYPE: "matter/subscribe_network_topology"})
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "not_supported"
    unsubscribe.assert_called_once_with()
