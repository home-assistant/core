"""The tests for Z-Wave JS device triggers."""

from unittest.mock import MagicMock, patch

import probatio
from probatio import to_field_list
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_get_device_automations
from pytest_homeassistant.typing import WebSocketGenerator
from pytest_unordered import unordered
from zwave_js_server.const import CommandClass
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components import automation
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.zwave_js import DOMAIN, device_trigger
from homeassistant.components.zwave_js.helpers import (
    async_get_node_status_sensor_entity_id,
    get_device_id,
    get_endpoint_device_id,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.setup import async_setup_component


async def test_no_controller_triggers(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, client, integration
) -> None:
    """Test that we do not get triggers for the controller."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, client.driver.controller.nodes[1]),
        integration.entry_id,
    )
    assert device
    assert (
        await async_get_device_automations(
            hass, DeviceAutomationType.TRIGGER, device.id
        )
        == []
    )


async def test_get_notification_notification_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test expected triggers from a device with Notification CC."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "event.notification.notification",
        "device_id": device.id,
        "command_class": CommandClass.NOTIFICATION,
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_if_notification_notification_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for event.notification.notification trigger firing."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # event, type, label
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.notification.notification",
                        "command_class": CommandClass.NOTIFICATION.value,
                        "type.": 6,
                        "event": 5,
                        "label": "Access Control",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.notification.notification - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
                # no type, event, label
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.notification.notification",
                        "command_class": CommandClass.NOTIFICATION.value,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.notification.notification2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake Notification CC notification
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": node.node_id,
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
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert (
        service_calls[0].data["some"] == "event.notification.notification - device"
        f" - zwave_js_notification - {CommandClass.NOTIFICATION}"
    )
    assert (
        service_calls[1].data["some"] == "event.notification.notification2 - device"
        f" - zwave_js_notification - {CommandClass.NOTIFICATION}"
    )


async def test_get_trigger_capabilities_notification_notification(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test capabilities from a notification.notification trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "event.notification.notification",
            "command_class": CommandClass.NOTIFICATION.value,
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == unordered(
        [
            {"name": "type.", "optional": True, "required": False, "type": "string"},
            {"name": "label", "optional": True, "required": False, "type": "string"},
            {"name": "event", "optional": True, "required": False, "type": "string"},
            {
                "name": "event_label",
                "optional": True,
                "required": False,
                "type": "string",
            },
        ]
    )


async def test_if_entry_control_notification_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for notification.entry_control trigger firing."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # event_type and data_type
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.notification.entry_control",
                        "command_class": CommandClass.ENTRY_CONTROL.value,
                        "event_type": 5,
                        "data_type": 2,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.notification.notification - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
                # no event_type and data_type
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.notification.entry_control",
                        "command_class": CommandClass.ENTRY_CONTROL.value,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.notification.notification2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake Entry Control CC notification
    event = Event(
        type="notification",
        data={
            "source": "node",
            "event": "notification",
            "nodeId": node.node_id,
            "endpointIndex": 0,
            "ccId": 111,
            "args": {
                "eventType": 5,
                "eventTypeLabel": "label 1",
                "dataType": 2,
                "dataTypeLabel": "label 2",
                "eventData": "555",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert (
        service_calls[0].data["some"] == "event.notification.notification - device"
        f" - zwave_js_notification - {CommandClass.ENTRY_CONTROL}"
    )
    assert (
        service_calls[1].data["some"] == "event.notification.notification2 - device"
        f" - zwave_js_notification - {CommandClass.ENTRY_CONTROL}"
    )


async def test_get_trigger_capabilities_entry_control_notification(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test capabilities from a notification.entry_control trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "event.notification.entry_control",
            "command_class": CommandClass.ENTRY_CONTROL.value,
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == unordered(
        [
            {
                "name": "event_type",
                "optional": True,
                "required": False,
                "type": "string",
            },
            {
                "name": "data_type",
                "optional": True,
                "required": False,
                "type": "string",
            },
        ]
    )


async def test_get_node_status_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test expected triggers from device with node status enabled."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    entity_id = async_get_node_status_sensor_entity_id(
        hass, device.id, entity_registry, device_registry
    )
    entity = entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "state.node_status",
        "device_id": device.id,
        "entity_id": entity.id,
        "metadata": {"secondary": True},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_if_node_status_change_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for node_status trigger firing."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    entity_id = async_get_node_status_sensor_entity_id(
        hass, device.id, entity_registry, device_registry
    )
    entity = entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # from
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "entity_id": entity.id,
                        "type": "state.node_status",
                        "from": "alive",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "state.node_status - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.from_state.state }}"
                            )
                        },
                    },
                },
                # no from or to
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "entity_id": entity.id,
                        "type": "state.node_status",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "state.node_status2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.from_state.state }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Test status change
    event = Event(
        "dead", data={"source": "node", "event": "dead", "nodeId": node.node_id}
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[0].data["some"] == "state.node_status - device - alive"
    assert service_calls[1].data["some"] == "state.node_status2 - device - alive"


async def test_if_node_status_change_fires_legacy(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for node_status trigger firing."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    entity_id = async_get_node_status_sensor_entity_id(
        hass, device.id, entity_registry, device_registry
    )
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # from
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "entity_id": entity_id,
                        "type": "state.node_status",
                        "from": "alive",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "state.node_status - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.from_state.state }}"
                            )
                        },
                    },
                },
                # no from or to
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "entity_id": entity_id,
                        "type": "state.node_status",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "state.node_status2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.from_state.state }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Test status change
    event = Event(
        "dead", data={"source": "node", "event": "dead", "nodeId": node.node_id}
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[0].data["some"] == "state.node_status - device - alive"
    assert service_calls[1].data["some"] == "state.node_status2 - device - alive"


async def test_get_trigger_capabilities_node_status(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test we get the expected capabilities from a node_status trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    entity_id = async_get_node_status_sensor_entity_id(
        hass, device.id, entity_registry, device_registry
    )
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "entity_id": entity_id,
            "type": "state.node_status",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "from",
            "optional": True,
            "required": False,
            "options": [
                ("asleep", "asleep"),
                ("awake", "awake"),
                ("dead", "dead"),
                ("alive", "alive"),
            ],
            "type": "select",
        },
        {
            "name": "to",
            "optional": True,
            "required": False,
            "options": [
                ("asleep", "asleep"),
                ("awake", "awake"),
                ("dead", "dead"),
                ("alive", "alive"),
            ],
            "type": "select",
        },
        {
            "name": "for",
            "optional": True,
            "required": False,
            "type": "positive_time_period_dict",
        },
    ]


async def test_get_basic_value_notification_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    ge_in_wall_dimmer_switch,
    integration,
) -> None:
    """Test we get the expected triggers from a zwave_js device with the Basic CC."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, ge_in_wall_dimmer_switch), integration.entry_id
    )
    assert device
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "event.value_notification.basic",
        "device_id": device.id,
        "command_class": CommandClass.BASIC,
        "property": "event",
        "property_key": None,
        "endpoint": 0,
        "subtype": "Endpoint 0",
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_if_basic_value_notification_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    ge_in_wall_dimmer_switch,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for event.value_notification.basic trigger firing."""
    node: Node = ge_in_wall_dimmer_switch
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, ge_in_wall_dimmer_switch), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # value
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "type": "event.value_notification.basic",
                        "device_id": device.id,
                        "command_class": CommandClass.BASIC.value,
                        "property": "event",
                        "property_key": None,
                        "endpoint": 0,
                        "subtype": "Endpoint 0",
                        "value": 0,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.value_notification.basic - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
                # no value
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "type": "event.value_notification.basic",
                        "device_id": device.id,
                        "command_class": CommandClass.BASIC.value,
                        "property": "event",
                        "property_key": None,
                        "endpoint": 0,
                        "subtype": "Endpoint 0",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.value_notification.basic2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake Basic CC value notification
    event = Event(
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
                "value": 0,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "Event value",
                    "min": 0,
                    "max": 255,
                },
                "ccVersion": 1,
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert (
        service_calls[0].data["some"] == "event.value_notification.basic - device"
        f" - zwave_js_value_notification - {CommandClass.BASIC}"
    )
    assert (
        service_calls[1].data["some"] == "event.value_notification.basic2 - device"
        f" - zwave_js_value_notification - {CommandClass.BASIC}"
    )


async def test_get_trigger_capabilities_basic_value_notification(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    ge_in_wall_dimmer_switch,
    integration,
) -> None:
    """Test we get the expected capabilities from a value_notification.basic trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, ge_in_wall_dimmer_switch), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "type": "event.value_notification.basic",
            "device_id": device.id,
            "command_class": CommandClass.BASIC.value,
            "property": "event",
            "property_key": None,
            "endpoint": 0,
            "subtype": "Endpoint 0",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "value",
            "optional": True,
            "required": False,
            "type": "integer",
            "valueMin": 0,
            "valueMax": 255,
        }
    ]


async def test_get_central_scene_value_notification_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    wallmote_central_scene,
    integration,
) -> None:
    """Test expected triggers from a device with Central Scene CC."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, wallmote_central_scene), integration.entry_id
    )
    assert device
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "event.value_notification.central_scene",
        "device_id": device.id,
        "command_class": CommandClass.CENTRAL_SCENE,
        "property": "scene",
        "property_key": "001",
        "endpoint": 0,
        "subtype": "Endpoint 0 Scene 001",
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_if_central_scene_value_notification_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    wallmote_central_scene,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for event.value_notification.central_scene trigger firing."""
    node: Node = wallmote_central_scene
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, wallmote_central_scene), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # value
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.value_notification.central_scene",
                        "command_class": CommandClass.CENTRAL_SCENE.value,
                        "property": "scene",
                        "property_key": "001",
                        "endpoint": 0,
                        "subtype": "Endpoint 0 Scene 001",
                        "value": 0,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.value_notification.central_scene - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
                # no value
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.value_notification.central_scene",
                        "command_class": CommandClass.CENTRAL_SCENE.value,
                        "property": "scene",
                        "property_key": "001",
                        "endpoint": 0,
                        "subtype": "Endpoint 0 Scene 001",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.value_notification.central_scene2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake Central Scene CC value notification
    event = Event(
        type="value notification",
        data={
            "source": "node",
            "event": "value notification",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Central Scene",
                "commandClass": 91,
                "endpoint": 0,
                "property": "scene",
                "propertyName": "scene",
                "propertyKey": "001",
                "value": 0,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "min": 0,
                    "max": 255,
                    "label": "Scene 004",
                    "states": {
                        "0": "KeyPressed",
                        "1": "KeyReleased",
                        "2": "KeyHeldDown",
                    },
                },
                "ccVersion": 1,
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert (
        service_calls[0].data["some"]
        == "event.value_notification.central_scene - device"
        " - zwave_js_value_notification"
        f" - {CommandClass.CENTRAL_SCENE}"
    )
    assert (
        service_calls[1].data["some"]
        == "event.value_notification.central_scene2 - device"
        " - zwave_js_value_notification"
        f" - {CommandClass.CENTRAL_SCENE}"
    )


async def test_get_trigger_capabilities_central_scene_value_notification(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    wallmote_central_scene,
    integration,
) -> None:
    """Test capabilities from value_notification.central_scene."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, wallmote_central_scene), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "type": "event.value_notification.central_scene",
            "device_id": device.id,
            "command_class": CommandClass.CENTRAL_SCENE.value,
            "property": "scene",
            "property_key": "001",
            "endpoint": 0,
            "subtype": "Endpoint 0 Scene 001",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "value",
            "optional": True,
            "required": False,
            "type": "select",
            "options": [
                ("0", "KeyPressed"),
                ("1", "KeyReleased"),
                ("2", "KeyHeldDown"),
            ],
        },
    ]


async def test_get_scene_activation_value_notification_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    hank_binary_switch,
    integration,
) -> None:
    """Test expected triggers from device with SceneActivation CC."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "event.value_notification.scene_activation",
        "device_id": device.id,
        "command_class": CommandClass.SCENE_ACTIVATION.value,
        "property": "sceneId",
        "property_key": None,
        "endpoint": 0,
        "subtype": "Endpoint 0",
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_if_scene_activation_value_notification_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    hank_binary_switch,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for event.value_notification.scene_activation trigger firing."""
    node: Node = hank_binary_switch
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # value
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.value_notification.scene_activation",
                        "command_class": CommandClass.SCENE_ACTIVATION.value,
                        "property": "sceneId",
                        "property_key": None,
                        "endpoint": 0,
                        "subtype": "Endpoint 0",
                        "value": 1,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.value_notification.scene_activation - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
                # No value
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.value_notification.scene_activation",
                        "command_class": CommandClass.SCENE_ACTIVATION.value,
                        "property": "sceneId",
                        "property_key": None,
                        "endpoint": 0,
                        "subtype": "Endpoint 0",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.value_notification.scene_activation2 - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.event_type}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake Scene Activation CC value notification
    event = Event(
        type="value notification",
        data={
            "source": "node",
            "event": "value notification",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Scene Activation",
                "commandClass": 43,
                "endpoint": 0,
                "property": "sceneId",
                "propertyName": "sceneId",
                "value": 1,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": True,
                    "min": 1,
                    "max": 255,
                    "label": "Scene ID",
                },
                "ccVersion": 1,
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert (
        service_calls[0].data["some"]
        == "event.value_notification.scene_activation - device"
        " - zwave_js_value_notification"
        f" - {CommandClass.SCENE_ACTIVATION}"
    )
    assert (
        service_calls[1].data["some"]
        == "event.value_notification.scene_activation2 - device"
        " - zwave_js_value_notification"
        f" - {CommandClass.SCENE_ACTIVATION}"
    )


async def test_get_trigger_capabilities_scene_activation_value_notification(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    hank_binary_switch,
    integration,
) -> None:
    """Test capabilities from value_notification.scene_activation."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "type": "event.value_notification.scene_activation",
            "device_id": device.id,
            "command_class": CommandClass.SCENE_ACTIVATION.value,
            "property": "sceneId",
            "property_key": None,
            "endpoint": 0,
            "subtype": "Endpoint 0",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "value",
            "optional": True,
            "required": False,
            "type": "integer",
            "valueMin": 1,
            "valueMax": 255,
        }
    ]


async def test_get_value_updated_value_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test we get the zwave_js.value_updated.value trigger from a zwave_js device."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "zwave_js.value_updated.value",
        "device_id": device.id,
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_get_triggers_endpoint_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that only the value_updated trigger is exposed for endpoint child devices.

    Node-based event triggers (notifications, value notifications, node status) always
    fire with the parent node's device_id, so they would never match a child device and
    are therefore not listed. The generic value_updated trigger works because it resolves
    the child device_id back to the node when attaching.
    """
    child_device = device_registry.async_get_child_device_by_identifier(
        get_endpoint_device_id(
            client.driver, climate_heatit_z_trm3, climate_heatit_z_trm3.endpoints[2]
        ),
        integration.entry_id,
    )
    assert child_device
    expected_zwave_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "zwave_js.value_updated.value",
        "device_id": child_device.id,
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, child_device.id
    )
    zwave_triggers = [t for t in triggers if t.get("domain") == DOMAIN]
    # Only the generic value_updated trigger is exposed for child devices; node-level
    # event triggers (notifications, value notifications, node status) are not.
    assert zwave_triggers == [expected_zwave_trigger]


@pytest.mark.parametrize(
    "get_device",
    [
        pytest.param(
            lambda reg, driver, node, entry: reg.async_get_device_by_identifier(
                get_device_id(driver, node), entry
            ),
            id="node_device",
        ),
        pytest.param(
            lambda reg, driver, node, entry: reg.async_get_child_device_by_identifier(
                get_endpoint_device_id(driver, node, node.endpoints[2]), entry
            ),
            id="child_device",
        ),
    ],
)
async def test_if_value_updated_value_fires_endpoint_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
    service_calls: list[ServiceCall],
    get_device: object,
) -> None:
    """Test value_updated.value trigger for a value moved to an endpoint child device.

    The air temperature values on endpoints 2-4 collide, so their entities now live on
    endpoint child devices. Verify the trigger fires whether it references the node
    device_id (backward compatibility) or the endpoint child device_id, and that it
    stays scoped to its own endpoint.
    """
    node = climate_heatit_z_trm3
    device = get_device(
        device_registry, client.driver, climate_heatit_z_trm3, integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "zwave_js.value_updated.value",
                        "command_class": CommandClass.SENSOR_MULTILEVEL.value,
                        "property": "Air temperature",
                        "property_key": None,
                        "endpoint": 2,
                        "from": 18.8,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "zwave_js.value_updated.value - "
                                "{{ trigger.platform }} - "
                                "{{ trigger.previous_value }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # A value update on the colliding endpoint 3 value must not fire the endpoint 2
    # trigger.
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Sensor",
                    "commandClass": 49,
                    "endpoint": 3,
                    "property": "Air temperature",
                    "newValue": 19.0,
                    "prevValue": 18.8,
                    "propertyName": "Air temperature",
                },
            },
        )
    )
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Sensor",
                    "commandClass": 49,
                    "endpoint": 2,
                    "property": "Air temperature",
                    "newValue": 19.0,
                    "prevValue": 18.8,
                    "propertyName": "Air temperature",
                },
            },
        )
    )
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert (
        service_calls[0].data["some"]
        == "zwave_js.value_updated.value - zwave_js.value_updated - 18.8"
    )


async def test_validate_value_updated_endpoint_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
) -> None:
    """Test endpoint scope is enforced in validation for endpoint child devices.

    The capabilities form pins the endpoint to the child device's endpoint(s), but a
    manually authored trigger must be rejected by backend validation too. Otherwise it
    could listen to an unrelated endpoint while reporting the child device's id.
    """
    child_device = device_registry.async_get_child_device_by_identifier(
        get_endpoint_device_id(
            client.driver, climate_heatit_z_trm3, climate_heatit_z_trm3.endpoints[2]
        ),
        integration.entry_id,
    )
    assert child_device

    base_config = {
        "platform": "device",
        "domain": DOMAIN,
        "device_id": child_device.id,
        "type": "zwave_js.value_updated.value",
        "command_class": CommandClass.SENSOR_MULTILEVEL.value,
        "property": "Air temperature",
        "property_key": None,
    }

    # The endpoint the child device covers validates.
    result = await device_trigger.async_validate_trigger_config(
        hass, {**base_config, "endpoint": 2}
    )
    assert result["endpoint"] == 2

    # A value on a different endpoint (3) exists on the node but is not covered by the
    # endpoint 2 child device, so validation rejects it.
    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_trigger.async_validate_trigger_config(
            hass, {**base_config, "endpoint": 3}
        )


async def test_if_notification_notification_fires_endpoint_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    shelly_qnsh_001P10_shutter: Node,
    integration: MockConfigEntry,
    service_calls: list[ServiceCall],
) -> None:
    """Test a notification trigger keeps reporting the node device id.

    Notification events are always dispatched with the node device_id (not a child
    device id), even when a value lives on a non-root endpoint, so a notification
    trigger stored with the node device_id before the child device change still fires.
    """
    node = shelly_qnsh_001P10_shutter
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "event.notification.notification",
                        "command_class": CommandClass.NOTIFICATION.value,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "event.notification.notification - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.event.data.command_class }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    node.receive_event(
        Event(
            type="notification",
            data={
                "source": "node",
                "event": "notification",
                "nodeId": node.node_id,
                "endpointIndex": 1,
                "ccId": 113,
                "args": {
                    "type": 6,
                    "event": 2,
                    "label": "Power Management",
                    "eventLabel": "AC mains disconnected",
                    "parameters": {},
                },
            },
        )
    )
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert (
        service_calls[0].data["some"]
        == f"event.notification.notification - device - {CommandClass.NOTIFICATION}"
    )


@pytest.mark.parametrize(
    ("trigger_extra", "event_type", "event_data"),
    [
        pytest.param(
            {
                "type": "event.notification.entry_control",
                "command_class": CommandClass.ENTRY_CONTROL.value,
                "event_type": 5,
                "data_type": 2,
            },
            "notification",
            {
                "endpointIndex": 1,
                "ccId": 111,
                "args": {
                    "eventType": 5,
                    "eventTypeLabel": "label 1",
                    "dataType": 2,
                    "dataTypeLabel": "label 2",
                    "eventData": "555",
                },
            },
            id="entry_control",
        ),
        pytest.param(
            {
                "type": "event.value_notification.basic",
                "command_class": CommandClass.BASIC.value,
                "property": "event",
                "property_key": None,
                "endpoint": 1,
                "subtype": "Endpoint 1",
                "value": 0,
            },
            "value notification",
            {
                "args": {
                    "commandClassName": "Basic",
                    "commandClass": 32,
                    "endpoint": 1,
                    "property": "event",
                    "propertyName": "event",
                    "value": 0,
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "label": "Event value",
                        "min": 0,
                        "max": 255,
                    },
                    "ccVersion": 1,
                },
            },
            id="basic",
        ),
        pytest.param(
            {
                "type": "event.value_notification.central_scene",
                "command_class": CommandClass.CENTRAL_SCENE.value,
                "property": "scene",
                "property_key": "001",
                "endpoint": 1,
                "subtype": "Endpoint 1 Scene 001",
                "value": 0,
            },
            "value notification",
            {
                "args": {
                    "commandClassName": "Central Scene",
                    "commandClass": 91,
                    "endpoint": 1,
                    "property": "scene",
                    "propertyName": "scene",
                    "propertyKey": "001",
                    "value": 0,
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "min": 0,
                        "max": 255,
                        "label": "Scene 004",
                        "states": {
                            "0": "KeyPressed",
                            "1": "KeyReleased",
                            "2": "KeyHeldDown",
                        },
                    },
                    "ccVersion": 1,
                },
            },
            id="central_scene",
        ),
        pytest.param(
            {
                "type": "event.value_notification.scene_activation",
                "command_class": CommandClass.SCENE_ACTIVATION.value,
                "property": "sceneId",
                "property_key": None,
                "endpoint": 1,
                "subtype": "Endpoint 1",
                "value": 1,
            },
            "value notification",
            {
                "args": {
                    "commandClassName": "Scene Activation",
                    "commandClass": 43,
                    "endpoint": 1,
                    "property": "sceneId",
                    "propertyName": "sceneId",
                    "value": 1,
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": True,
                        "min": 1,
                        "max": 255,
                        "label": "Scene ID",
                    },
                    "ccVersion": 1,
                },
            },
            id="scene_activation",
        ),
    ],
)
async def test_if_event_device_trigger_fires_endpoint_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    shelly_qnsh_001P10_shutter: Node,
    integration: MockConfigEntry,
    service_calls: list[ServiceCall],
    trigger_extra: dict[str, object],
    event_type: str,
    event_data: dict[str, object],
) -> None:
    """Test event-based device triggers keep reporting the node device id.

    Notification and value notification events are always dispatched with the node
    device_id (not a child device id), even when they originate from a value on a
    non-root endpoint. So event-based triggers stored with the node device_id before
    the child device change still fire.
    """
    node = shelly_qnsh_001P10_shutter
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        **trigger_extra,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": "{{ trigger.event.data.command_class }}"
                        },
                    },
                },
            ]
        },
    )

    node.receive_event(
        Event(
            type=event_type,
            data={
                "source": "node",
                "event": event_type,
                "nodeId": node.node_id,
                **event_data,
            },
        )
    )
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == trigger_extra["command_class"]


async def test_if_value_updated_value_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for zwave_js.value_updated.value trigger firing."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "zwave_js.value_updated.value",
                        "command_class": CommandClass.DOOR_LOCK.value,
                        "property": "latchStatus",
                        "property_key": None,
                        "endpoint": None,
                        "from": "open",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "zwave_js.value_updated.value - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.previous_value }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake value update that shouldn't trigger
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "insideHandlesCanOpenDoor",
                "newValue": [True, False, False, False],
                "prevValue": [False, False, False, False],
                "propertyName": "insideHandlesCanOpenDoor",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Publish fake value update that should trigger
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "latchStatus",
                "newValue": "closed",
                "prevValue": "open",
                "propertyName": "latchStatus",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert (
        service_calls[0].data["some"]
        == "zwave_js.value_updated.value - zwave_js.value_updated - open"
    )


async def test_value_updated_value_no_driver(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test zwave_js.value_updated.value trigger with missing driver."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    driver = client.driver
    client.driver = None

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "zwave_js.value_updated.value",
                        "command_class": CommandClass.DOOR_LOCK.value,
                        "property": "latchStatus",
                        "property_key": None,
                        "endpoint": None,
                        "from": "open",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "zwave_js.value_updated.value - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.previous_value }}"
                            )
                        },
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    client.driver = driver

    # No trigger as automation failed to setup.
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "latchStatus",
                "newValue": "closed",
                "prevValue": "open",
                "propertyName": "latchStatus",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 0


async def test_get_trigger_capabilities_value_updated_value(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test capabilities from zwave_js.value_updated.value trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "zwave_js.value_updated.value",
            "command_class": CommandClass.DOOR_LOCK.value,
            "property": "latchStatus",
            "property_key": None,
            "endpoint": None,
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "command_class",
            "required": True,
            "type": "select",
            "options": [
                ("133", "Association"),
                ("128", "Battery"),
                ("98", "Door Lock"),
                ("122", "Firmware Update Meta Data"),
                ("114", "Manufacturer Specific"),
                ("113", "Notification"),
                ("152", "Security"),
                ("99", "User Code"),
                ("134", "Version"),
            ],
        },
        {"name": "property", "required": True, "type": "string"},
        {"name": "property_key", "optional": True, "required": False, "type": "string"},
        {"name": "endpoint", "optional": True, "required": False, "type": "string"},
        {"name": "from", "optional": True, "required": False, "type": "string"},
        {"name": "to", "optional": True, "required": False, "type": "string"},
    ]


async def test_get_trigger_capabilities_value_updated_value_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    climate_heatit_z_trm3,
    integration,
) -> None:
    """Test the endpoint is pinned for a value_updated trigger on a child device."""
    child_device = device_registry.async_get_child_device_by_identifier(
        get_endpoint_device_id(
            client.driver, climate_heatit_z_trm3, climate_heatit_z_trm3.endpoints[2]
        ),
        integration.entry_id,
    )
    assert child_device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": child_device.id,
            "type": "zwave_js.value_updated.value",
            "command_class": CommandClass.SENSOR_MULTILEVEL.value,
            "property": "Air temperature",
            "property_key": None,
            "endpoint": 2,
        },
    )
    assert capabilities and "extra_fields" in capabilities
    fields = to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    )
    endpoint_field = next(field for field in fields if field["name"] == "endpoint")
    # The endpoint is required and restricted to the child device's own endpoint.
    assert endpoint_field["required"] is True
    assert [option[0] for option in endpoint_field["options"]] == ["2"]
    # The command classes come from the child's own endpoint (endpoint 2), which carries
    # Multilevel Sensor (its air temperature value), not just the root endpoint's.
    command_class_field = next(
        field for field in fields if field["name"] == "command_class"
    )
    assert str(CommandClass.SENSOR_MULTILEVEL.value) in [
        option[0] for option in command_class_field["options"]
    ]


async def test_get_trigger_capabilities_value_updated_value_group_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    aeotec_zwa046,
    integration,
) -> None:
    """Test the endpoint is pinned to the group's endpoints for a group child device."""
    node = aeotec_zwa046
    child_device = device_registry.async_get_child_device_by_identifier(
        get_endpoint_device_id(client.driver, node, node.endpoint_groups[1]),
        integration.entry_id,
    )
    assert child_device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": child_device.id,
            "type": "zwave_js.value_updated.value",
            "command_class": CommandClass.METER.value,
            "property": "value",
            "property_key": 65537,
            "endpoint": 1,
        },
    )
    assert capabilities and "extra_fields" in capabilities
    fields = to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    )
    endpoint_field = next(field for field in fields if field["name"] == "endpoint")
    # The endpoint is restricted to both endpoints of the "Clamp 1" group.
    assert endpoint_field["required"] is True
    assert sorted(option[0] for option in endpoint_field["options"]) == ["1", "2"]


async def test_get_trigger_capabilities_value_updated_value_stale_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
) -> None:
    """Test capabilities for a child device whose endpoint no longer exists don't raise."""
    node = climate_heatit_z_trm3
    child_device = device_registry.async_get_child_device_by_identifier(
        get_endpoint_device_id(client.driver, node, node.endpoints[2]),
        integration.entry_id,
    )
    assert child_device
    # Simulate a stale child device: its endpoint is gone from the node but the child
    # device is still in the registry (e.g. before a re-interview prunes it).
    del node.endpoints[2]

    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": child_device.id,
            "type": "zwave_js.value_updated.value",
            "command_class": CommandClass.SENSOR_MULTILEVEL.value,
            "property": "Air temperature",
            "property_key": None,
            "endpoint": 2,
        },
    )
    assert capabilities and "extra_fields" in capabilities


async def test_get_value_updated_config_parameter_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test value_updated.config_parameter trigger from a device."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "type": "zwave_js.value_updated.config_parameter",
        "device_id": device.id,
        "property": 3,
        "property_key": None,
        "endpoint": 0,
        "command_class": CommandClass.CONFIGURATION.value,
        "subtype": "3 (Beeper) on endpoint 0",
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert expected_trigger in triggers


async def test_if_value_updated_config_parameter_fires(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
) -> None:
    """Test for zwave_js.value_updated.config_parameter trigger firing."""
    node: Node = lock_schlage_be469
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "zwave_js.value_updated.config_parameter",
                        "property": 3,
                        "property_key": None,
                        "endpoint": 0,
                        "command_class": CommandClass.CONFIGURATION.value,
                        "subtype": "3 (Beeper)",
                        "from": 255,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "zwave_js.value_updated.config_parameter - "
                                "{{ trigger.platform}} - "
                                "{{ trigger.previous_value_raw }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Publish fake value update
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 3,
                "newValue": 0,
                "prevValue": 255,
                "propertyName": "Beeper",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert (
        service_calls[0].data["some"]
        == "zwave_js.value_updated.config_parameter - zwave_js.value_updated - 255"
    )


async def test_get_trigger_capabilities_value_updated_config_parameter_range(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test capabilities from a range config_parameter trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "zwave_js.value_updated.config_parameter",
            "property": 6,
            "property_key": None,
            "endpoint": 0,
            "command_class": CommandClass.CONFIGURATION.value,
            "subtype": "6 (User Slot Status)",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "from",
            "optional": True,
            "required": False,
            "valueMin": 0,
            "valueMax": 255,
            "type": "integer",
        },
        {
            "name": "to",
            "optional": True,
            "required": False,
            "valueMin": 0,
            "valueMax": 255,
            "type": "integer",
        },
    ]


async def test_get_trigger_capabilities_value_updated_config_parameter_enumerated(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test capabilities from an enumerated config_parameter trigger."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "zwave_js.value_updated.config_parameter",
            "property": 3,
            "property_key": None,
            "endpoint": 0,
            "command_class": CommandClass.CONFIGURATION.value,
            "subtype": "3 (Beeper)",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "from",
            "optional": True,
            "required": False,
            "options": [("0", "Disable Beeper"), ("255", "Enable Beeper")],
            "type": "select",
        },
        {
            "name": "to",
            "optional": True,
            "required": False,
            "options": [("0", "Disable Beeper"), ("255", "Enable Beeper")],
            "type": "select",
        },
    ]


async def test_failure_scenarios(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    hank_binary_switch,
    integration,
) -> None:
    """Test failure scenarios."""
    with pytest.raises(HomeAssistantError):
        await device_trigger.async_attach_trigger(
            hass, {"type": "failed.test", "device_id": "invalid_device_id"}, None, {}
        )

    with pytest.raises(HomeAssistantError):
        await device_trigger.async_attach_trigger(
            hass,
            {"type": "event.failed_type", "device_id": "invalid_device_id"},
            None,
            {},
        )

    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device

    with pytest.raises(HomeAssistantError):
        await device_trigger.async_attach_trigger(
            hass, {"type": "failed.test", "device_id": device.id}, None, {}
        )

    with pytest.raises(HomeAssistantError):
        await device_trigger.async_attach_trigger(
            hass,
            {"type": "event.failed_type", "device_id": device.id},
            None,
            {},
        )

    with pytest.raises(HomeAssistantError):
        await device_trigger.async_attach_trigger(
            hass,
            {"type": "state.failed_type", "device_id": device.id},
            None,
            {},
        )

    with (
        patch(
            "homeassistant.components.zwave_js.device_trigger.async_get_node_from_device_id",
            return_value=None,
        ),
        patch(
            "homeassistant.components.zwave_js.helpers.get_zwave_value_from_config",
            return_value=None,
        ),
    ):
        assert (
            await device_trigger.async_get_trigger_capabilities(
                hass, {"type": "failed.test", "device_id": "invalid_device_id"}
            )
            == {}
        )

    with pytest.raises(HomeAssistantError):
        async_get_node_status_sensor_entity_id(hass, "invalid_device_id")

    INVALID_CONFIG = {
        "platform": "device",
        "domain": DOMAIN,
        "device_id": device.id,
        "type": "zwave_js.value_updated.value",
        "command_class": CommandClass.DOOR_LOCK.value,
        "property": 9999,
        "property_key": 9999,
        "endpoint": 9999,
    }

    # Test that invalid config raises exception
    with pytest.raises(
        probatio.Invalid,
        match=r"^Value 32-98-9999-9999-9999 can't be found on node Node\(node_id=32\)$",
    ) as exc_info:
        await device_trigger.async_validate_trigger_config(hass, INVALID_CONFIG)
    assert exc_info.value.path == []

    # Unload entry so we can verify that validation will pass on an invalid config
    # since we return early
    await hass.config_entries.async_unload(integration.entry_id)
    assert (
        await device_trigger.async_validate_trigger_config(hass, INVALID_CONFIG)
        == INVALID_CONFIG
    )

    # Test invalid device ID fails validation
    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_trigger.async_validate_trigger_config(
            hass,
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": "invalid_device_id",
                "type": "zwave_js.value_updated.value",
                "command_class": CommandClass.DOOR_LOCK.value,
                "property": 9999,
                "property_key": 9999,
                "endpoint": 9999,
            },
        )


async def test_missing_value_websocket_subscribe_trigger(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    client,
    hank_binary_switch,
    integration,
) -> None:
    """Test the subscribe_trigger command reports a missing value as invalid."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id(
        {
            "type": "subscribe_trigger",
            "trigger": {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": device.id,
                "type": "zwave_js.value_updated.value",
                "command_class": CommandClass.DOOR_LOCK.value,
                "property": 9999,
                "property_key": 9999,
                "endpoint": 9999,
            },
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_format",
        "message": (
            "Value 32-98-9999-9999-9999 can't be found on node Node(node_id=32) "
            "at 'trigger[0]'"
        ),
    }


def test_trigger_schema_coerces_string_values() -> None:
    """Test trigger schemas accept int and string for numeric fields."""
    for command_class_value in (
        CommandClass.CENTRAL_SCENE.value,
        str(CommandClass.CENTRAL_SCENE.value),
    ):
        for value in (2, "2"):
            config = device_trigger.TRIGGER_SCHEMA(
                {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": "device123",
                    "type": "event.value_notification.central_scene",
                    "command_class": command_class_value,
                    "property": "scene",
                    "property_key": "001",
                    "endpoint": 0,
                    "subtype": "Endpoint 0 Scene 001",
                    "value": value,
                }
            )
            assert config["command_class"] == CommandClass.CENTRAL_SCENE.value
            assert config["value"] == 2

    for command_class_value in (
        CommandClass.DOOR_LOCK.value,
        str(CommandClass.DOOR_LOCK.value),
    ):
        config = device_trigger.TRIGGER_SCHEMA(
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": "device123",
                "type": "zwave_js.value_updated.value",
                "command_class": command_class_value,
                "property": "latchStatus",
            }
        )
        assert config["command_class"] == CommandClass.DOOR_LOCK.value


@pytest.mark.parametrize(
    "identifier",
    [
        # A device kept after a node replace only has the hardware identifier.
        "{node_device_id}-0:0:0",
        # A SmartStart placeholder.
        "provision_12345-67890",
    ],
)
async def test_get_triggers_device_without_node(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    identifier: str,
) -> None:
    """Test a device without a node has no Z-Wave JS triggers."""
    node_device_id = get_device_id(client.driver, lock_schlage_be469)[1]
    device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={(DOMAIN, identifier.format(node_device_id=node_device_id))},
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )

    assert triggers == []
