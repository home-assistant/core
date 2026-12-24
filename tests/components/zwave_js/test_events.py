"""Test Z-Wave JS events."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from zwave_js_server.const import CommandClass
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node, NodeDataType

from homeassistant.components.zwave_js.helpers import get_device_id
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return []


async def test_scenes(
    hass: HomeAssistant, hank_binary_switch, integration, client
) -> None:
    """Test scene events."""
    # just pick a random node to fake the value notification events
    node = hank_binary_switch
    events = async_capture_events(hass, "zwave_js_value_notification")

    # Publish fake Basic Set value notification
    event = Event(
        type="value notification",
        data={
            "source": "node",
            "event": "value notification",
            "nodeId": 32,
            "args": {
                "commandClassName": "Basic",
                "commandClass": 32,
                "endpoint": 0,
                "property": "event",
                "propertyName": "event",
                "value": 255,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "min": 0,
                    "max": 255,
                    "label": "Event value",
                },
                "ccVersion": 1,
            },
        },
    )
    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["home_id"] == client.driver.controller.home_id
    assert events[0].data["node_id"] == 32
    assert events[0].data["endpoint"] == 0
    assert events[0].data["command_class"] == 32
    assert events[0].data["command_class_name"] == "Basic"
    assert events[0].data["label"] == "Event value"
    assert events[0].data["value"] == 255
    assert events[0].data["value_raw"] == 255

    # Publish fake Scene Activation value notification
    event = Event(
        type="value notification",
        data={
            "source": "node",
            "event": "value notification",
            "nodeId": 32,
            "args": {
                "commandClassName": "Scene Activation",
                "commandClass": 43,
                "endpoint": 0,
                "property": "SceneID",
                "propertyName": "SceneID",
                "value": 16,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "min": 0,
                    "max": 255,
                    "label": "Scene ID",
                },
                "ccVersion": 3,
            },
        },
    )
    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 2
    assert events[1].data["command_class"] == 43
    assert events[1].data["command_class_name"] == "Scene Activation"
    assert events[1].data["label"] == "Scene ID"
    assert events[1].data["value"] == 16
    assert events[1].data["value_raw"] == 16

    # Publish fake Central Scene value notification
    event = Event(
        type="value notification",
        data={
            "source": "node",
            "event": "value notification",
            "nodeId": 32,
            "args": {
                "commandClassName": "Central Scene",
                "commandClass": 91,
                "endpoint": 0,
                "property": "scene",
                "propertyKey": "001",
                "propertyName": "scene",
                "propertyKeyName": "001",
                "value": 4,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "min": 0,
                    "max": 255,
                    "label": "Scene 001",
                    "states": {
                        "0": "KeyPressed",
                        "1": "KeyReleased",
                        "2": "KeyHeldDown",
                        "3": "KeyPressed2x",
                        "4": "KeyPressed3x",
                        "5": "KeyPressed4x",
                        "6": "KeyPressed5x",
                    },
                },
                "ccVersion": 3,
            },
        },
    )
    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 3
    assert events[2].data["command_class"] == 91
    assert events[2].data["command_class_name"] == "Central Scene"
    assert events[2].data["label"] == "Scene 001"
    assert events[2].data["value"] == "KeyPressed3x"
    assert events[2].data["value_raw"] == 4


async def test_notifications(
    hass: HomeAssistant, hank_binary_switch, integration, client
) -> None:
    """Test notification events."""
    # just pick a random node to fake the value notification events
    node = hank_binary_switch
    events = async_capture_events(hass, "zwave_js_notification")

    # Publish fake Notification CC notification
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": 32,
            "endpointIndex": 0,
            "ccId": 113,
            "args": {
                "type": 6,
                "event": 5,
                "label": "Access Control",
                "eventLabel": "Keypad lock operation",
                "parameters": {"userId": 1},
            },
        },
    )
    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["home_id"] == client.driver.controller.home_id
    assert events[0].data["node_id"] == 32
    assert events[0].data["endpoint"] == 0
    assert events[0].data["type"] == 6
    assert events[0].data["event"] == 5
    assert events[0].data["label"] == "Access Control"
    assert events[0].data["event_label"] == "Keypad lock operation"
    assert events[0].data["parameters"]["userId"] == 1
    assert events[0].data["command_class"] == CommandClass.NOTIFICATION
    assert events[0].data["command_class_name"] == "Notification"

    # Publish fake Entry Control CC notification
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": 32,
            "endpointIndex": 0,
            "ccId": 111,
            "args": {
                "eventType": 5,
                "eventTypeLabel": "test1",
                "dataType": 2,
                "dataTypeLabel": "test2",
                "eventData": "555",
            },
        },
    )

    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 2
    assert events[1].data["home_id"] == client.driver.controller.home_id
    assert events[1].data["node_id"] == 32
    assert events[0].data["endpoint"] == 0
    assert events[1].data["event_type"] == 5
    assert events[1].data["event_type_label"] == "test1"
    assert events[1].data["data_type"] == 2
    assert events[1].data["data_type_label"] == "test2"
    assert events[1].data["event_data"] == "555"
    assert events[1].data["command_class"] == CommandClass.ENTRY_CONTROL
    assert events[1].data["command_class_name"] == "Entry Control"

    # Publish fake Multilevel Switch CC notification
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": 32,
            "endpointIndex": 0,
            "ccId": 38,
            "args": {"eventType": 4, "eventTypeLabel": "test1", "direction": "up"},
        },
    )

    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 3
    assert events[2].data["home_id"] == client.driver.controller.home_id
    assert events[2].data["node_id"] == 32
    assert events[0].data["endpoint"] == 0
    assert events[2].data["event_type"] == 4
    assert events[2].data["event_type_label"] == "test1"
    assert events[2].data["direction"] == "up"
    assert events[2].data["command_class"] == CommandClass.SWITCH_MULTILEVEL
    assert events[2].data["command_class_name"] == "Multilevel Switch"

    # Publish fake Battery CC notification
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": 32,
            "endpointIndex": 0,
            "ccId": 128,
            "args": {
                "eventType": "battery low",
                "urgency": 1,
            },
        },
    )

    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(events) == 4
    assert events[3].data["home_id"] == client.driver.controller.home_id
    assert events[3].data["node_id"] == 32
    assert events[3].data["endpoint"] == 0
    assert events[3].data["event_type"] == "battery low"
    assert events[3].data["urgency"] == 1
    assert events[3].data["command_class"] == CommandClass.BATTERY
    assert events[3].data["command_class_name"] == "Battery"


@pytest.mark.parametrize("platforms", [[Platform.SWITCH]])
async def test_value_updated(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    vision_security_zl7432,
    integration,
    client,
) -> None:
    """Test value updated events."""
    node = vision_security_zl7432
    # Add states to the value we are updating to ensure the translation happens
    node.values["7-37-1-currentValue"].metadata.data["states"] = {"1": "on", "0": "off"}
    events = async_capture_events(hass, "zwave_js_value_updated")

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 7,
            "args": {
                "commandClassName": "Switch Binary",
                "commandClass": 37,
                "endpoint": 1,
                "property": "currentValue",
                "newValue": 1,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )

    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["home_id"] == client.driver.controller.home_id
    assert events[0].data["node_id"] == 7
    # The event always carries the node device_id for backward compatibility.
    node_device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, vision_security_zl7432),
        integration.entry_id,
    )
    assert node_device
    assert events[0].data["device_id"] == node_device.id
    assert events[0].data["entity_id"] == "switch.in_wall_dual_relay_switch"
    assert events[0].data["command_class"] == CommandClass.SWITCH_BINARY
    assert events[0].data["command_class_name"] == "Switch Binary"
    assert events[0].data["endpoint"] == 1
    assert events[0].data["property_name"] == "currentValue"
    assert events[0].data["property"] == "currentValue"
    assert events[0].data["value"] == "on"
    assert events[0].data["value_raw"] == 1

    # Try a value updated event on a value we aren't watching to make sure
    # no event fires
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 7,
            "args": {
                "commandClassName": "Basic",
                "commandClass": 32,
                "endpoint": 1,
                "property": "currentValue",
                "newValue": 1,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )

    node.receive_event(event)
    # wait for the event
    await hass.async_block_till_done()
    # We should only still have captured one event
    assert len(events) == 1


async def test_power_level_notification(
    hass: HomeAssistant, hank_binary_switch, integration, client
) -> None:
    """Test power level notification events."""
    # just pick a random node to fake the notification event
    node = hank_binary_switch
    events = async_capture_events(hass, "zwave_js_notification")

    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": 7,
            "endpointIndex": 0,
            "ccId": 115,
            "args": {
                "commandClassName": "Powerlevel",
                "commandClass": 115,
                "testNodeId": 1,
                "status": 0,
                "acknowledgedFrames": 2,
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["command_class_name"] == "Powerlevel"
    assert events[0].data["command_class"] == 115
    assert events[0].data["test_node_id"] == 1
    assert events[0].data["status"] == 0
    assert events[0].data["acknowledged_frames"] == 2


async def test_unknown_notification(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    hank_binary_switch,
    integration,
    client,
) -> None:
    """Test behavior of unknown notification type events."""
    # just pick a random node to fake the notification event
    node = hank_binary_switch

    # We emit the event directly so we can skip any validation and event handling
    # by the lib. We will use a class that is guaranteed not to be recognized
    notification_obj = AsyncMock()
    notification_obj.node = node
    node.emit("notification", {"notification": notification_obj})

    assert f"Unhandled notification type: {notification_obj}" in caplog.text

    notification_events = async_capture_events(hass, "zwave_js_notification")

    # Test a valid notification with an unsupported command class
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": node.node_id,
            "endpointIndex": 0,
            "ccId": 0,
            "args": {
                "commandClassName": "No Operation",
                "commandClass": 0,
                "testNodeId": 1,
                "status": 0,
                "acknowledgedFrames": 2,
            },
        },
    )
    node.receive_event(event)

    assert not notification_events


def _send_node_events(node: Node) -> None:
    """Send a value notification, a notification and an assumed state value update.

    The value update is for the Binary Switch on endpoint 1 of the Vision ZL7432.
    """
    node.receive_event(
        Event(
            type="value notification",
            data={
                "source": "node",
                "event": "value notification",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Basic",
                    "commandClass": 32,
                    "endpoint": 0,
                    "property": "event",
                    "propertyName": "event",
                    "value": 255,
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "min": 0,
                        "max": 255,
                        "label": "Event value",
                    },
                    "ccVersion": 1,
                },
            },
        )
    )
    node.receive_event(
        Event(
            type="notification",
            data={
                "source": "node",
                "event": "notification",
                "nodeId": node.node_id,
                "endpointIndex": 0,
                "ccId": 115,
                "args": {
                    "commandClassName": "Powerlevel",
                    "commandClass": 115,
                    "testNodeId": 1,
                    "status": 0,
                    "acknowledgedFrames": 2,
                },
            },
        )
    )
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Binary Switch",
                    "commandClass": 37,
                    "endpoint": 1,
                    "property": "currentValue",
                    "newValue": 1,
                    "prevValue": 0,
                    "propertyName": "currentValue",
                },
            },
        )
    )


async def test_node_events_fire_once_after_reinterview(
    hass: HomeAssistant,
    client: MagicMock,
    vision_security_zl7432: Node,
    vision_security_zl7432_state: NodeDataType,
    integration: MockConfigEntry,
) -> None:
    """Test that a re-interviewed node fires each bus event once.

    The driver emits "ready" again after every re-interview. A value notification,
    a notification and an update of an assumed state value must each fire one bus
    event afterwards.
    """
    # Capture the three bus events
    node = vision_security_zl7432
    value_notification_events = async_capture_events(
        hass, "zwave_js_value_notification"
    )
    notification_events = async_capture_events(hass, "zwave_js_notification")
    value_updated_events = async_capture_events(hass, "zwave_js_value_updated")

    # Re-interview the node twice
    for _ in range(2):
        client.driver.receive_event(
            Event(
                type="ready",
                data={
                    "source": "node",
                    "event": "ready",
                    "nodeId": node.node_id,
                    "nodeState": vision_security_zl7432_state,
                },
            )
        )
        await hass.async_block_till_done()

    # Send one node event of each kind
    _send_node_events(node)
    await hass.async_block_till_done()

    # Each node event fired one bus event
    assert len(value_notification_events) == 1
    assert len(notification_events) == 1
    assert len(value_updated_events) == 1


async def test_value_added_after_reinterview_fires_value_updated_once(
    hass: HomeAssistant,
    client: MagicMock,
    vision_security_zl7432: Node,
    vision_security_zl7432_state: NodeDataType,
    integration: MockConfigEntry,
) -> None:
    """Test an assumed state value that a re-interviewed node adds later.

    An update of that value must fire one zwave_js_value_updated event.
    """
    # Capture the bus event
    node = vision_security_zl7432
    value_updated_events = async_capture_events(hass, "zwave_js_value_updated")

    # Re-interview the node twice
    for _ in range(2):
        client.driver.receive_event(
            Event(
                type="ready",
                data={
                    "source": "node",
                    "event": "ready",
                    "nodeId": node.node_id,
                    "nodeState": vision_security_zl7432_state,
                },
            )
        )
        await hass.async_block_till_done()

    # Add a Binary Switch value on endpoint 3
    node.receive_event(
        Event(
            type="value added",
            data={
                "source": "node",
                "event": "value added",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Binary Switch",
                    "commandClass": 37,
                    "endpoint": 3,
                    "property": "currentValue",
                    "propertyName": "currentValue",
                    "metadata": {
                        "type": "boolean",
                        "readable": True,
                        "writeable": False,
                        "label": "Current value",
                    },
                    "value": False,
                },
            },
        )
    )

    # Update the added value
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Binary Switch",
                    "commandClass": 37,
                    "endpoint": 3,
                    "property": "currentValue",
                    "newValue": True,
                    "prevValue": False,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    await hass.async_block_till_done()

    # The update fired one bus event
    assert len(value_updated_events) == 1


async def test_node_events_fire_no_bus_events_after_unload(
    hass: HomeAssistant,
    vision_security_zl7432: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that a node fires no bus events after its config entry is unloaded."""
    # Capture the three bus events
    node = vision_security_zl7432
    value_notification_events = async_capture_events(
        hass, "zwave_js_value_notification"
    )
    notification_events = async_capture_events(hass, "zwave_js_notification")
    value_updated_events = async_capture_events(hass, "zwave_js_value_updated")

    # Unload the config entry
    await hass.config_entries.async_unload(integration.entry_id)
    await hass.async_block_till_done()

    # Send one node event of each kind
    _send_node_events(node)
    await hass.async_block_till_done()

    # No node event fired a bus event
    assert not value_notification_events
    assert not notification_events
    assert not value_updated_events
