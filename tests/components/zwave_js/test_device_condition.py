"""The tests for Z-Wave JS device conditions."""

from unittest.mock import MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_get_device_automations
from pytest_homeassistant.typing import WebSocketGenerator
from zwave_js_server.const import CommandClass
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components import automation
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.zwave_js import DOMAIN, device_condition
from homeassistant.components.zwave_js.helpers import (
    get_device_id,
    get_endpoint_device_id,
    get_zwave_value_from_config,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.setup import async_setup_component


async def test_get_conditions(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test we get the expected onditions from a zwave_js."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device
    config_value = list(lock_schlage_be469.get_configuration_values().values())[0]
    value_id = config_value.value_id
    name = config_value.property_name

    expected_conditions = [
        {
            "condition": "device",
            "domain": DOMAIN,
            "type": "node_status",
            "device_id": device.id,
            "metadata": {},
        },
        {
            "condition": "device",
            "domain": DOMAIN,
            "type": "config_parameter",
            "device_id": device.id,
            "value_id": value_id,
            "subtype": f"{config_value.property_} ({name}) on endpoint 0",
            "metadata": {},
        },
        {
            "condition": "device",
            "domain": DOMAIN,
            "type": "value",
            "device_id": device.id,
            "metadata": {},
        },
    ]
    conditions = await async_get_device_automations(
        hass, DeviceAutomationType.CONDITION, device.id
    )
    for condition in expected_conditions:
        assert condition in conditions

    # Test that we don't return actions for a controller node
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, client.driver.controller.nodes[1]),
        integration.entry_id,
    )
    assert device
    assert (
        await async_get_device_automations(
            hass, DeviceAutomationType.CONDITION, device.id
        )
        == []
    )


async def test_get_conditions_endpoint_child_device(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that endpoint child devices expose no Z-Wave JS conditions.

    Conditions are node-scoped (node status, config parameters, value) and would
    duplicate the parent node device's list if exposed on child devices.
    """
    child_device = device_registry.async_get_child_device_by_identifier(
        get_endpoint_device_id(
            client.driver, climate_heatit_z_trm3, climate_heatit_z_trm3.endpoints[2]
        ),
        integration.entry_id,
    )
    assert child_device
    conditions = await async_get_device_automations(
        hass, DeviceAutomationType.CONDITION, child_device.id
    )
    zwave_conditions = [c for c in conditions if c.get("domain") == DOMAIN]
    assert zwave_conditions == []


async def test_node_status_state(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for node_status conditions."""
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
                    "trigger": {"platform": "event", "event_type": "test_event1"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "node_status",
                            "status": "alive",
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "alive - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
                {
                    "trigger": {"platform": "event", "event_type": "test_event2"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "node_status",
                            "status": "awake",
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "awake - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
                {
                    "trigger": {"platform": "event", "event_type": "test_event3"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "node_status",
                            "status": "asleep",
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "asleep - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
                {
                    "trigger": {"platform": "event", "event_type": "test_event4"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "node_status",
                            "status": "dead",
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "dead - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    hass.bus.async_fire("test_event1")
    hass.bus.async_fire("test_event2")
    hass.bus.async_fire("test_event3")
    hass.bus.async_fire("test_event4")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "alive - event - test_event1"

    event = Event(
        "wake up",
        data={
            "source": "node",
            "event": "wake up",
            "nodeId": lock_schlage_be469.node_id,
        },
    )
    lock_schlage_be469.receive_event(event)
    await hass.async_block_till_done()

    hass.bus.async_fire("test_event1")
    hass.bus.async_fire("test_event2")
    hass.bus.async_fire("test_event3")
    hass.bus.async_fire("test_event4")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "awake - event - test_event2"

    event = Event(
        "sleep",
        data={"source": "node", "event": "sleep", "nodeId": lock_schlage_be469.node_id},
    )
    lock_schlage_be469.receive_event(event)
    await hass.async_block_till_done()

    hass.bus.async_fire("test_event1")
    hass.bus.async_fire("test_event2")
    hass.bus.async_fire("test_event3")
    hass.bus.async_fire("test_event4")
    await hass.async_block_till_done()
    assert len(service_calls) == 3
    assert service_calls[2].data["some"] == "asleep - event - test_event3"

    event = Event(
        "dead",
        data={"source": "node", "event": "dead", "nodeId": lock_schlage_be469.node_id},
    )
    lock_schlage_be469.receive_event(event)
    await hass.async_block_till_done()

    hass.bus.async_fire("test_event1")
    hass.bus.async_fire("test_event2")
    hass.bus.async_fire("test_event3")
    hass.bus.async_fire("test_event4")
    await hass.async_block_till_done()
    assert len(service_calls) == 4
    assert service_calls[3].data["some"] == "dead - event - test_event4"


async def test_config_parameter_state(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for config_parameter conditions."""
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
                    "trigger": {"platform": "event", "event_type": "test_event1"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "config_parameter",
                            "value_id": f"{lock_schlage_be469.node_id}-112-0-3",
                            "subtype": "3 (Beeper)",
                            "value": 255,
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "Beeper - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
                {
                    "trigger": {"platform": "event", "event_type": "test_event2"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "config_parameter",
                            "value_id": f"{lock_schlage_be469.node_id}-112-0-6",
                            "subtype": "6 (User Slot Status)",
                            "value": 1,
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "User Slot Status - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    hass.bus.async_fire("test_event1")
    hass.bus.async_fire("test_event2")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "Beeper - event - test_event1"

    # Flip Beeper state to not match condition
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": lock_schlage_be469.node_id,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 3,
                "newValue": 0,
                "prevValue": 255,
            },
        },
    )
    lock_schlage_be469.receive_event(event)

    # Flip User Slot Status to match condition
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": lock_schlage_be469.node_id,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 6,
                "newValue": 1,
                "prevValue": 117440512,
            },
        },
    )
    lock_schlage_be469.receive_event(event)

    hass.bus.async_fire("test_event1")
    hass.bus.async_fire("test_event2")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "User Slot Status - event - test_event2"


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(255, id="raw_value"),
        pytest.param("Enable Beeper", id="state_label"),
    ],
)
async def test_value_state(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    value: int | str,
) -> None:
    """Test for value conditions."""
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
                    "trigger": {"platform": "event", "event_type": "test_event1"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "value",
                            "command_class": 112,
                            "property": 3,
                            "value": value,
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "value - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "value - event - test_event1"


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
@pytest.mark.parametrize(
    ("condition_value", "expected_calls"),
    [
        pytest.param(18.8, 1, id="matches"),
        pytest.param(0, 0, id="no_match"),
    ],
)
async def test_value_state_endpoint_child_device(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    get_device: object,
    condition_value: float,
    expected_calls: int,
) -> None:
    """Test value condition for a value moved to an endpoint child device.

    The air temperature value on endpoint 2 now lives on a child device. Verify the
    condition reads the correct endpoint value whether it references the node device_id
    (backward compatibility) or the endpoint child device_id.
    """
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
                    "trigger": {"platform": "event", "event_type": "test_event1"},
                    "condition": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": "value",
                            "command_class": CommandClass.SENSOR_MULTILEVEL.value,
                            "property": "Air temperature",
                            "endpoint": 2,
                            "value": condition_value,
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "value - {{ trigger.platform }} "
                                "- {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == expected_calls


async def test_get_condition_capabilities_node_status(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test we don't get capabilities from a node_status condition."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device

    capabilities = await device_condition.async_get_condition_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "node_status",
        },
    )
    assert capabilities and "extra_fields" in capabilities
    assert probatio.to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "status",
            "required": True,
            "type": "select",
            "options": [
                ("asleep", "asleep"),
                ("awake", "awake"),
                ("dead", "dead"),
                ("alive", "alive"),
            ],
        }
    ]


async def test_get_condition_capabilities_value(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test we get the expected capabilities from a value condition."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, lock_schlage_be469), integration.entry_id
    )
    assert device

    capabilities = await device_condition.async_get_condition_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "value",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    cc_options = [
        ("133", "Association"),
        ("128", "Battery"),
        ("98", "Door Lock"),
        ("122", "Firmware Update Meta Data"),
        ("114", "Manufacturer Specific"),
        ("113", "Notification"),
        ("152", "Security"),
        ("99", "User Code"),
        ("134", "Version"),
    ]

    assert probatio.to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "command_class",
            "required": True,
            "options": cc_options,
            "type": "select",
        },
        {"name": "property", "required": True, "type": "string"},
        {"name": "property_key", "optional": True, "required": False, "type": "string"},
        {"name": "endpoint", "optional": True, "required": False, "type": "string"},
        {"name": "value", "required": True, "type": "string"},
    ]


async def test_get_condition_capabilities_config_parameter(
    hass: HomeAssistant,
    client,
    climate_radio_thermostat_ct100_plus,
    integration,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test we get the expected capabilities from a config_parameter condition."""
    node = climate_radio_thermostat_ct100_plus
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_radio_thermostat_ct100_plus),
        integration.entry_id,
    )
    assert device

    # Test enumerated type param
    capabilities = await device_condition.async_get_condition_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "config_parameter",
            "value_id": f"{node.node_id}-112-0-1",
            "subtype": "1 (Temperature Reporting Threshold)",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert probatio.to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "value",
            "required": True,
            "options": [
                ("0", "Disabled"),
                ("1", "0.5° F"),
                ("2", "1.0° F"),
                ("3", "1.5° F"),
                ("4", "2.0° F"),
            ],
            "type": "select",
        }
    ]

    # Test range type param
    capabilities = await device_condition.async_get_condition_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "config_parameter",
            "value_id": f"{node.node_id}-112-0-10",
            "subtype": "10 (Temperature Reporting Filter)",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert probatio.to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "value",
            "required": True,
            "type": "integer",
            "valueMin": 0,
            "valueMax": 124,
        }
    ]

    # Test undefined type param
    capabilities = await device_condition.async_get_condition_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device.id,
            "type": "config_parameter",
            "value_id": f"{node.node_id}-112-0-2",
            "subtype": "2 (HVAC Settings)",
        },
    )
    assert not capabilities


async def test_failure_scenarios(
    hass: HomeAssistant,
    client,
    hank_binary_switch,
    integration,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test failure scenarios."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device

    with pytest.raises(HomeAssistantError):
        await device_condition.async_condition_from_config(
            hass, {"type": "failed.test", "device_id": device.id}
        )

    with (
        patch(
            "homeassistant.components.zwave_js.device_condition.async_get_node_from_device_id",
            return_value=None,
        ),
        patch(
            "homeassistant.components.zwave_js.device_condition.get_zwave_value_from_config",
            return_value=None,
        ),
    ):
        assert (
            await device_condition.async_get_condition_capabilities(
                hass, {"type": "failed.test", "device_id": device.id}
            )
            == {}
        )

    INVALID_CONFIG = {
        "condition": "device",
        "domain": DOMAIN,
        "device_id": device.id,
        "type": "value",
        "command_class": CommandClass.DOOR_LOCK.value,
        "property": 9999,
        "property_key": 9999,
        "endpoint": 9999,
        "value": 9999,
    }

    # Test that invalid config raises exception
    with pytest.raises(
        probatio.Invalid,
        match=r"^Value 32-98-9999-9999-9999 can't be found on node Node\(node_id=32\)$",
    ) as exc_info:
        await device_condition.async_validate_condition_config(hass, INVALID_CONFIG)
    assert exc_info.value.path == []

    # Unload entry so we can verify that validation will pass on an invalid config
    # since we return early
    await hass.config_entries.async_unload(integration.entry_id)
    assert (
        await device_condition.async_validate_condition_config(hass, INVALID_CONFIG)
        == INVALID_CONFIG
    )

    # Test invalid device ID fails validation
    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_condition.async_validate_condition_config(
            hass,
            {
                "condition": "device",
                "domain": DOMAIN,
                "type": "value",
                "device_id": "invalid_device_id",
                "command_class": CommandClass.DOOR_LOCK.value,
                "property": 9999,
                "property_key": 9999,
                "endpoint": 9999,
                "value": 9999,
            },
        )


async def test_missing_value_websocket_test_condition(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    client,
    hank_binary_switch,
    integration,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the test_condition command reports a missing value as invalid."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, hank_binary_switch), integration.entry_id
    )
    assert device
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "device",
                "domain": DOMAIN,
                "device_id": device.id,
                "type": "value",
                "command_class": CommandClass.DOOR_LOCK.value,
                "property": 9999,
                "property_key": 9999,
                "endpoint": 9999,
                "value": 9999,
            },
        }
    )
    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_format",
        "message": (
            "Value 32-98-9999-9999-9999 can't be found on node Node(node_id=32) "
            "at 'condition'"
        ),
    }


async def test_get_value_from_config_failure(
    hass: HomeAssistant, client, hank_binary_switch, integration
) -> None:
    """Test get_value_from_config invalid value ID."""
    with pytest.raises(probatio.Invalid):
        get_zwave_value_from_config(
            hank_binary_switch,
            {
                "command_class": CommandClass.SCENE_ACTIVATION.value,
                "property": "sceneId",
                "property_key": 15,
                "endpoint": 10,
            },
        )


def test_condition_schema_coerces_string_command_class() -> None:
    """Test that VALUE condition schema accepts both int and string command_class."""
    for command_class_value in (
        CommandClass.DOOR_LOCK.value,
        str(CommandClass.DOOR_LOCK.value),
    ):
        config = device_condition.CONDITION_SCHEMA(
            {
                "condition": "device",
                "domain": DOMAIN,
                "device_id": "device123",
                "type": "value",
                "command_class": command_class_value,
                "property": "latchStatus",
                "value": "open",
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
async def test_get_conditions_device_without_node(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    identifier: str,
) -> None:
    """Test a device without a node has no Z-Wave JS conditions."""
    node_device_id = get_device_id(client.driver, lock_schlage_be469)[1]
    device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={(DOMAIN, identifier.format(node_device_id=node_device_id))},
    )

    conditions = await async_get_device_automations(
        hass, DeviceAutomationType.CONDITION, device.id
    )

    assert conditions == []
