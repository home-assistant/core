"""Tests for the Z-Wave JS LLM tools."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components.zwave_js.const import DOMAIN
from homeassistant.components.zwave_js.helpers import get_device_id
from homeassistant.components.zwave_js.llm import async_get_tools
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "zwave_js__get_network_status"
LOCK_ENTITY = "lock.touchscreen_deadbolt"


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test",
        context=None,
        language="en",
        assistant="conversation",
        device_id=None,
    )


async def _async_get_api(
    hass: HomeAssistant, admin_user: MockUser, llm_context: llm.LLMContext
) -> llm.APIInstance:
    """Return the Home Assistant API instance for an admin user."""
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


def _device(
    device_registry: dr.DeviceRegistry,
    entry: MockConfigEntry,
    client: MagicMock,
    node: Node,
) -> dr.DeviceEntry:
    """Return the device of a node."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), entry.entry_id
    )
    assert device
    return device


def _node_event(node: Node, event: str, **data: Any) -> None:
    """Send a node event."""
    node.receive_event(
        Event(event, {"source": "node", "event": event, "nodeId": node.node_id, **data})
    )


@pytest.mark.usefixtures("integration")
async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test the tool is only offered on the Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None

    tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert tools is not None
    assert [tool.name for tool in tools.tools] == [TOOL_NAME]
    assert tools.prompt is None


async def test_async_get_tools_without_entry(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test the tool is not offered without a Z-Wave JS config entry."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT) is None


async def test_async_get_tools_disabled_entry(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test the tool is not offered with only a disabled config entry."""
    MockConfigEntry(domain=DOMAIN, disabled_by=ConfigEntryDisabler.USER).add_to_hass(
        hass
    )

    assert async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT) is None


@pytest.mark.usefixtures("integration")
async def test_tool_metadata(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test the tool is offered to an admin with the right metadata."""
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    tool = next(tool for tool in api.tools if tool.name == TOOL_NAME)
    assert tool.integration == DOMAIN
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


async def test_network_overview(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    multisensor_6: Node,
    hank_binary_switch: Node,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test the network overview lists dead nodes and incomplete interviews."""
    _node_event(hank_binary_switch, "dead")
    _node_event(lock_schlage_be469, "interview started")
    _node_event(lock_schlage_be469, "interview stage completed", stageName="NodeInfo")
    await hass.async_block_till_done()
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))

    switch_device = _device(device_registry, integration, client, hank_binary_switch)
    lock_device = _device(device_registry, integration, client, lock_schlage_be469)
    assert result == llm.ToolResult(
        data={
            "networks": [
                {
                    "entry_id": integration.entry_id,
                    "title": integration.title,
                    "server_connection": "connected",
                    "config_entry_state": "loaded",
                    "server_version": "1.0.0",
                    "driver_version": "6.0.0-beta.0",
                    "controller_status": "ready",
                    # The controller node, the multisensor, the switch and the lock
                    "node_count": 4,
                    "dead_count": 1,
                    # The multisensor fixture is asleep
                    "asleep_count": 1,
                    "incomplete_interview_count": 1,
                    "dead_nodes": [
                        {
                            "device_id": switch_device.id,
                            "name": switch_device.name,
                            "node_id": 32,
                            "status": "dead",
                        }
                    ],
                    "incomplete_interview_nodes": [
                        {
                            "device_id": lock_device.id,
                            "name": lock_device.name,
                            "node_id": 20,
                            "status": "alive",
                            "interview_stage": "NodeInfo",
                            "interview_in_progress": True,
                        }
                    ],
                }
            ]
        }
    )
    client.async_send_command.assert_not_called()


async def test_node_by_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    hank_binary_switch: Node,
    multisensor_6: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test the node status of a mains node with route statistics."""
    _node_event(
        hank_binary_switch,
        "statistics updated",
        statistics={
            "commandsTX": 1,
            "commandsRX": 2,
            "commandsDroppedTX": 3,
            "commandsDroppedRX": 4,
            "timeoutResponse": 5,
            "rtt": 6,
            "rssi": -70,
            "lwr": {
                "protocolDataRate": 3,
                "rssi": -60,
                # Node 99 is not in the network anymore
                "repeaters": [52, 99],
                "repeaterRSSI": [-50, -55],
                "routeFailedBetween": [],
            },
            "nlwr": {
                "protocolDataRate": 1,
                # RSSI error value: no signal detected
                "rssi": 125,
                "repeaters": [],
                "repeaterRSSI": [],
                "routeFailedBetween": [],
            },
            "lastSeen": "2026-11-30T12:00:00+0000",
        },
    )
    switch_device = device_registry.async_update_device(
        _device(device_registry, integration, client, hank_binary_switch).id,
        name_by_user="Hallway switch",
    )
    assert switch_device
    sensor_device = _device(device_registry, integration, client, multisensor_6)
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": switch_device.id})
    )

    assert result == llm.ToolResult(
        data={
            "device_id": switch_device.id,
            "name": "Hallway switch",
            "node_id": 32,
            "status": "alive",
            "interview_complete": True,
            "last_seen": "2026-11-30T12:00:00+00:00",
            "power_source": "mains",
            "is_controller_node": False,
            "statistics": {
                "commands_dropped_tx": 3,
                "commands_dropped_rx": 4,
                "timeout_response": 5,
                "rssi": -70,
                "rtt": 6,
                "last_working_route": {
                    "protocol_data_rate": "zwave_100k",
                    "rssi": -60,
                    "repeaters": [
                        {
                            "device_id": sensor_device.id,
                            "name": sensor_device.name,
                            "node_id": 52,
                        },
                        {"node_id": 99},
                    ],
                },
                "next_to_last_working_route": {
                    "protocol_data_rate": "zwave_9k6",
                    "repeaters": [],
                },
            },
            "network": {
                "entry_id": integration.entry_id,
                "title": integration.title,
                "server_connection": "connected",
                "config_entry_state": "loaded",
            },
        }
    )
    client.async_send_command.assert_not_called()


@pytest.mark.parametrize(
    ("rssi", "expected_rssi"),
    [
        pytest.param({"rssi": -70}, {"rssi": -70}, id="rssi"),
        # RSSI error value: receiver saturated
        pytest.param({"rssi": 126}, {}, id="rssi_error"),
        pytest.param({}, {}, id="no_rssi"),
    ],
)
async def test_node_by_entity_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    rssi: dict[str, int],
    expected_rssi: dict[str, int],
) -> None:
    """Test the node status of an always listening battery node by entity ID."""
    _node_event(
        lock_schlage_be469,
        "statistics updated",
        statistics={
            "commandsTX": 1,
            "commandsRX": 2,
            "commandsDroppedTX": 0,
            "commandsDroppedRX": 0,
            "timeoutResponse": 0,
            **rssi,
        },
    )
    lock_device = _device(device_registry, integration, client, lock_schlage_be469)
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"entity_id": LOCK_ENTITY})
    )

    assert result == llm.ToolResult(
        data={
            "device_id": lock_device.id,
            "name": lock_device.name,
            "node_id": 20,
            "status": "alive",
            "interview_complete": True,
            "power_source": "battery",
            "battery": {"level": 100},
            "is_controller_node": False,
            "statistics": {
                "commands_dropped_tx": 0,
                "commands_dropped_rx": 0,
                "timeout_response": 0,
                **expected_rssi,
            },
            "network": {
                "entry_id": integration.entry_id,
                "title": integration.title,
                "server_connection": "connected",
                "config_entry_state": "loaded",
            },
        }
    )


CHILD_DEVICE_ENTITY = "sensor.floor_thermostat_room_sensor_air_temperature"


@pytest.mark.parametrize("argument", ["entity_id", "device_id"])
async def test_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    argument: str,
) -> None:
    """Test an endpoint child device resolves to the main device of its node."""
    entity_entry = entity_registry.async_get(CHILD_DEVICE_ENTITY)
    assert entity_entry
    assert entity_entry.device_id
    main_device = _device(device_registry, integration, client, climate_heatit_z_trm3)
    # The entity is on an endpoint child device, not on the main device
    assert entity_entry.device_id != main_device.id
    child_ids = {"entity_id": CHILD_DEVICE_ENTITY, "device_id": entity_entry.device_id}
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {argument: child_ids[argument]})
    )

    assert not result.error
    assert result.data["device_id"] == main_device.id
    assert result.data["node_id"] == climate_heatit_z_trm3.node_id


@pytest.fixture
def node(request: pytest.FixtureRequest) -> Node:
    """Return the node fixture named by the test parameter."""
    return request.getfixturevalue(request.param)


MAINS_STATUS = "113-0-Power Management-Mains status"


@pytest.mark.parametrize(
    ("node", "removed_values", "power_source", "battery"),
    [
        pytest.param(
            "multisensor_6",
            [],
            "battery",
            {"level": 100},
            id="battery_cc_not_listed_on_root",
        ),
        pytest.param(
            "lock_schlage_be469",
            ["128-0-level"],
            "battery",
            None,
            id="battery_cc_without_level",
        ),
        pytest.param("hank_binary_switch", [], "mains", None, id="no_battery"),
        pytest.param(
            "ring_keypad",
            [],
            "battery",
            {"level": 100, "backup": False, "disconnected": False},
            id="mains_disconnected",
        ),
        pytest.param(
            "climate_adc_t3000",
            [],
            "mains",
            {"level": 100},
            id="mains_reconnected",
        ),
        pytest.param(
            "zooz_zac36_titan_valve_actuator",
            [MAINS_STATUS],
            "mains",
            {"level": 0, "backup": True, "disconnected": True},
            id="backup_battery",
        ),
    ],
    indirect=["node"],
)
async def test_power_source(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    node: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    removed_values: list[str],
    power_source: str,
    battery: dict[str, int | bool] | None,
) -> None:
    """Test the power source and battery state of a node."""
    for value_id in removed_values:
        node.values.pop(f"{node.node_id}-{value_id}")
    device = _device(device_registry, integration, client, node)
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": device.id})
    )

    assert not result.error
    assert result.data["power_source"] == power_source
    assert result.data.get("battery") == battery


async def test_power_source_unknown_mains_status(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    zooz_zac36_titan_valve_actuator: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test a mains status other than disconnected or re-connected is ignored."""
    node = zooz_zac36_titan_valve_actuator
    node.values[f"{node.node_id}-{MAINS_STATUS}"].update({"value": 0})
    device = _device(device_registry, integration, client, node)
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": device.id})
    )

    # The backup battery tells the device runs on mains
    assert result.data["power_source"] == "mains"


@pytest.mark.parametrize(
    ("events", "interview_stage", "interview_in_progress"),
    [
        pytest.param(
            [("interview stage completed", {"stageName": "NodeInfo"})],
            "NodeInfo",
            True,
            id="in_progress",
        ),
        pytest.param(
            [
                (
                    "interview failed",
                    {"args": {"errorMessage": "error", "isFinal": True}},
                )
            ],
            "Failed",
            False,
            id="failed",
        ),
    ],
)
async def test_node_not_ready(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    events: list[tuple[str, dict[str, Any]]],
    interview_stage: str,
    interview_in_progress: bool,
) -> None:
    """Test a node with an incomplete interview has no power source."""
    _node_event(lock_schlage_be469, "interview started")
    for event, data in events:
        _node_event(lock_schlage_be469, event, **data)
    await hass.async_block_till_done()
    lock_device = _device(device_registry, integration, client, lock_schlage_be469)
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": lock_device.id})
    )

    assert result == llm.ToolResult(
        data={
            "device_id": lock_device.id,
            "name": lock_device.name,
            "node_id": 20,
            "status": "alive",
            "interview_complete": False,
            "interview_stage": interview_stage,
            "interview_in_progress": interview_in_progress,
            "is_controller_node": False,
            "statistics": {
                "commands_dropped_tx": 0,
                "commands_dropped_rx": 0,
                "timeout_response": 0,
            },
            "network": {
                "entry_id": integration.entry_id,
                "title": integration.title,
                "server_connection": "connected",
                "config_entry_state": "loaded",
            },
        }
    )


async def test_controller_node(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test the node status of the controller node."""
    controller_node = client.driver.controller.nodes[1]
    controller_device = _device(device_registry, integration, client, controller_node)
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": controller_device.id})
    )

    assert result.data["is_controller_node"] is True
    assert result.data["interview_stage"] == "Complete"
    assert result.data["power_source"] == "mains"


async def test_disconnected_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    multisensor_6: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test both modes report a disconnected server for an unloaded entry."""
    sensor_device = _device(device_registry, integration, client, multisensor_6)
    api = await _async_get_api(hass, hass_admin_user, llm_context)
    await hass.config_entries.async_unload(integration.entry_id)
    assert integration.state is ConfigEntryState.NOT_LOADED
    disconnected = {
        "entry_id": integration.entry_id,
        "title": integration.title,
        "server_connection": "disconnected",
        "config_entry_state": "not_loaded",
    }

    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))
    assert result == llm.ToolResult(data={"networks": [disconnected]})

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": sensor_device.id})
    )
    assert result == llm.ToolResult(
        data={"device_id": sensor_device.id, "network": disconnected}
    )


async def test_disconnected_setup_retry(
    hass: HomeAssistant,
    client: MagicMock,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test the overview reports a disconnected server for an entry in setup retry."""
    client.connect.side_effect = TimeoutError
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))

    assert result == llm.ToolResult(
        data={
            "networks": [
                {
                    "entry_id": entry.entry_id,
                    "title": entry.title,
                    "server_connection": "disconnected",
                    "config_entry_state": "setup_retry",
                }
            ]
        }
    )


async def test_overview_multiple_entries(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test the overview has one item per config entry, skipping disabled ones."""
    other_entry = MockConfigEntry(domain=DOMAIN, title="Other network")
    other_entry.add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, disabled_by=ConfigEntryDisabler.USER).add_to_hass(
        hass
    )
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))

    assert [
        (network["entry_id"], network["server_connection"])
        for network in result.data["networks"]
    ] == [
        (integration.entry_id, "connected"),
        (other_entry.entry_id, "disconnected"),
    ]


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        pytest.param("driver", None, id="no_driver"),
        pytest.param("connected", False, id="client_disconnected"),
    ],
)
async def test_disconnected_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    multisensor_6: Node,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    attribute: str,
    value: bool | None,
) -> None:
    """Test both modes report a disconnected server for a loaded entry."""
    sensor_device = _device(device_registry, integration, client, multisensor_6)
    api = await _async_get_api(hass, hass_admin_user, llm_context)
    setattr(client, attribute, value)
    disconnected = {
        "entry_id": integration.entry_id,
        "title": integration.title,
        "server_connection": "disconnected",
        "config_entry_state": "loaded",
    }

    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))
    assert result == llm.ToolResult(data={"networks": [disconnected]})

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": sensor_device.id})
    )
    assert result == llm.ToolResult(
        data={"device_id": sensor_device.id, "network": disconnected}
    )


@pytest.mark.usefixtures("integration")
async def test_unknown_device(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test an unknown device gives an error result."""
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": "unknown"})
    )

    assert result == llm.ToolResult(
        data={"error": "Device unknown not found"}, error=True
    )


@pytest.mark.usefixtures("integration")
async def test_device_of_other_integration(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test a device of another integration gives an error result."""
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id, identifiers={("other", "1")}
    )
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": other_device.id})
    )

    assert result == llm.ToolResult(
        data={"error": f"Device {other_device.id} is not a Z-Wave device"},
        error=True,
    )


async def test_device_without_node(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    integration: MockConfigEntry,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test a Z-Wave device without a node gives an error result."""
    device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={(DOMAIN, "provision_1234")},
    )
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"device_id": device.id})
    )

    assert result == llm.ToolResult(
        data={"error": f"Device {device.id} has no Z-Wave node"}, error=True
    )


@pytest.mark.usefixtures("integration")
async def test_unknown_entity(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test an entity that is not a Z-Wave entity gives an error result."""
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"entity_id": "light.unknown"})
    )

    assert result == llm.ToolResult(
        data={"error": "Entity light.unknown is not a Z-Wave entity"}, error=True
    )


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"device_id": "abc", "entity_id": LOCK_ENTITY},
            "Give either device_id or entity_id, not both",
            id="device_id_and_entity_id",
        ),
        pytest.param(
            {"entity_id": "not an entity"},
            "Entity ID not an entity is an invalid entity ID",
            id="invalid_entity_id",
        ),
    ],
)
@pytest.mark.usefixtures("integration")
async def test_invalid_input(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    tool_args: dict[str, str],
    error: str,
) -> None:
    """Test invalid arguments give an error result."""
    api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, tool_args))

    assert result == llm.ToolResult(data={"error": error}, error=True)
