"""Test the Z-Wave JS cover platform."""

import copy
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zwave_js_server.const import (
    CURRENT_STATE_PROPERTY,
    CURRENT_VALUE_PROPERTY,
    TARGET_STATE_PROPERTY,
    CommandClass,
    SetValueStatus,
)
from zwave_js_server.const.command_class.window_covering import (
    WindowCoveringPropertyKey,
)
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverDeviceClass,
    CoverEntityCapabilityAttribute,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.zwave_js.const import DOMAIN, LOGGER
from homeassistant.components.zwave_js.helpers import ZwaveValueMatcher, get_device_id
from homeassistant.const import STATE_UNKNOWN, EntityStateAttribute, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import replace_value_of_zwave_value

WINDOW_COVER_ENTITY = "cover.zws_12"
GDC_COVER_ENTITY = "cover.aeon_labs_garage_door_controller_gen5"
BLIND_COVER_ENTITY = "cover.window_blind_controller"
SHUTTER_COVER_ENTITY = "cover.flush_shutter"
AEOTEC_SHUTTER_COVER_ENTITY = "cover.nano_shutter_v_3"
FIBARO_FGR_222_SHUTTER_COVER_ENTITY = "cover.test_location_fgr_222_test_cover"
FIBARO_FGR_223_SHUTTER_COVER_ENTITY = "cover.test_location_fgr_223_test_cover"
SHELLY_WAVE_SHUTTER_COVER_ENTITY = "cover.shelly_fw_14_2_0_test_cover"
LOGGER.setLevel(logging.DEBUG)


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.COVER]


@pytest.fixture(name="window_covering_outbound_bottom_no_position")
def window_covering_outbound_bottom_no_position_fixture(
    client: MagicMock,
    window_covering_outbound_bottom_state: dict[str, Any],
) -> Node:
    """Load a Window Covering node that does not support setting a position."""
    node_state = copy.deepcopy(window_covering_outbound_bottom_state)
    for value in node_state["values"]:
        if value.get("commandClass") != CommandClass.WINDOW_COVERING:
            continue
        if value.get("propertyKey") != 13:
            continue
        value["propertyKey"] = 12
        value["propertyKeyName"] = "Outbound Bottom (no position)"
        if "metadata" in value and "ccSpecific" in value["metadata"]:
            value["metadata"]["ccSpecific"]["parameter"] = 12
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


async def test_window_cover(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the cover entity."""
    node = chain_actuator_zws12
    state = hass.states.get(WINDOW_COVER_ENTITY)

    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.WINDOW
    )

    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    # Test setting position
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY, CoverServiceArgument.POSITION: 50},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 6
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"] == 50

    client.async_send_command.reset_mock()

    # Test setting position
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY, CoverServiceArgument.POSITION: 0},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 6
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test opening
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 6
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"]

    client.async_send_command.reset_mock()

    # Test stop after opening
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    open_args = client.async_send_command.call_args_list[0][0][0]
    assert open_args["command"] == "node.set_value"
    assert open_args["nodeId"] == 6
    assert open_args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "Open",
    }
    assert not open_args["value"]

    # Test position update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 6,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)
    client.async_send_command.reset_mock()

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    # Test closing
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 6
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test stop after closing
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    open_args = client.async_send_command.call_args_list[0][0][0]
    assert open_args["command"] == "node.set_value"
    assert open_args["nodeId"] == 6
    assert open_args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "Open",
    }
    assert not open_args["value"]

    client.async_send_command.reset_mock()

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 6,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 0,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED


async def test_fibaro_fgr222_shutter_cover(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr222_shutter: Node,
    integration: MockConfigEntry,
) -> None:
    """Test tilt function of the Fibaro Shutter devices."""
    state = hass.states.get(FIBARO_FGR_222_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND

    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    # Test opening tilts
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: FIBARO_FGR_222_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 42
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 145,
        "property": "fibaro",
        "propertyKey": "venetianBlindsTilt",
    }
    assert args["value"] == 99

    client.async_send_command.reset_mock()

    # Test closing tilts
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: FIBARO_FGR_222_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 42
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 145,
        "property": "fibaro",
        "propertyKey": "venetianBlindsTilt",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test setting tilt position
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: FIBARO_FGR_222_SHUTTER_COVER_ENTITY,
            CoverServiceArgument.TILT_POSITION: 12,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 42
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 145,
        "property": "fibaro",
        "propertyKey": "venetianBlindsTilt",
    }
    assert args["value"] == 12

    # Test some tilt
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 42,
            "args": {
                "commandClassName": "Manufacturer Proprietary",
                "commandClass": 145,
                "endpoint": 0,
                "property": "fibaro",
                "propertyKey": "venetianBlindsTilt",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "fibaro",
                "propertyKeyName": "venetianBlindsTilt",
            },
        },
    )
    fibaro_fgr222_shutter.receive_event(event)
    state = hass.states.get(FIBARO_FGR_222_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100


async def test_fibaro_fgr223_shutter_cover(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr223_shutter: Node,
    integration: MockConfigEntry,
) -> None:
    """Test tilt function of the Fibaro Shutter devices."""
    state = hass.states.get(FIBARO_FGR_223_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND

    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    # Test opening tilts
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: FIBARO_FGR_223_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 10
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 99

    client.async_send_command.reset_mock()
    # Test closing tilts
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: FIBARO_FGR_223_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 10
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()
    # Test setting tilt position
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: FIBARO_FGR_223_SHUTTER_COVER_ENTITY,
            CoverServiceArgument.TILT_POSITION: 12,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 10
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 12

    # Test some tilt
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 10,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 2,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    fibaro_fgr223_shutter.receive_event(event)
    state = hass.states.get(FIBARO_FGR_223_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100


async def test_shelly_wave_shutter_cover_with_tilt(
    hass: HomeAssistant,
    client: MagicMock,
    qubino_shutter_firmware_14_2_0: Node,
    integration: MockConfigEntry,
) -> None:
    """Test tilt function of the Shelly Wave Shutter with firmware 14.2.0.

    When parameter 71 is set to 1 (Venetian mode), endpoint 2 controls the tilt.
    """
    state = hass.states.get(SHELLY_WAVE_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND

    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    # Test opening tilts
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: SHELLY_WAVE_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 99

    client.async_send_command.reset_mock()

    # Test closing tilts
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: SHELLY_WAVE_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test setting tilt position
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: SHELLY_WAVE_SHUTTER_COVER_ENTITY,
            CoverServiceArgument.TILT_POSITION: 12,
        },
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 12

    # Test some tilt
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 5,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 2,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    qubino_shutter_firmware_14_2_0.receive_event(event)
    state = hass.states.get(SHELLY_WAVE_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100


async def test_aeotec_nano_shutter_cover(
    hass: HomeAssistant,
    client: MagicMock,
    aeotec_nano_shutter: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Aeotec Nano Shutter cover entity stop command logic."""
    node = aeotec_nano_shutter
    state = hass.states.get(AEOTEC_SHUTTER_COVER_ENTITY)

    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.SHUTTER
    )

    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    # Test opening
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: AEOTEC_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 3
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"]

    client.async_send_command.reset_mock()

    # Test stop after opening
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: AEOTEC_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    open_args = client.async_send_command.call_args_list[0][0][0]
    assert open_args["command"] == "node.set_value"
    assert open_args["nodeId"] == 3
    assert open_args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "On",
    }
    assert not open_args["value"]

    # Test position update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 6,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    client.async_send_command.reset_mock()

    state = hass.states.get(AEOTEC_SHUTTER_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    # Test closing
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: AEOTEC_SHUTTER_COVER_ENTITY},
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 3
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test stop after closing
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: AEOTEC_SHUTTER_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    open_args = client.async_send_command.call_args_list[0][0][0]
    assert open_args["command"] == "node.set_value"
    assert open_args["nodeId"] == 3
    assert open_args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "On",
    }
    assert not open_args["value"]


async def test_blind_cover(
    hass: HomeAssistant,
    client: MagicMock,
    iblinds_v2: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a blind cover entity."""
    state = hass.states.get(BLIND_COVER_ENTITY)

    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND


async def test_graber_blind_cover(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    iblinds_v2_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test a Graber/Bali/Spring Fashion cover is discovered as a blind cover."""
    node_state = copy.deepcopy(iblinds_v2_state)
    node_state["manufacturerId"] = 0x026E
    node_state["productId"] = 0x5A31
    node_state["productType"] = 0x4353
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        COVER_DOMAIN,
        DOMAIN,
        f"{client.driver.controller.home_id}.{node.node_id}"
        f"-{CommandClass.SWITCH_MULTILEVEL}-0-{CURRENT_VALUE_PROPERTY}",
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND


async def test_shutter_cover(
    hass: HomeAssistant,
    client: MagicMock,
    qubino_shutter: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a shutter cover entity."""
    state = hass.states.get(SHUTTER_COVER_ENTITY)

    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.SHUTTER
    )


async def test_motor_barrier_cover(
    hass: HomeAssistant,
    client: MagicMock,
    gdc_zw062: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the cover entity."""
    node = gdc_zw062

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.GARAGE
    )

    assert state.state == CoverState.CLOSED

    # Test open
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: GDC_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 12
    assert args["value"] == 255
    assert args["valueId"] == {
        "commandClass": 102,
        "endpoint": 0,
        "property": "targetState",
    }

    # state doesn't change until currentState value update is received
    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    client.async_send_command.reset_mock()

    # Test close
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: GDC_COVER_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 12
    assert args["value"] == 0
    assert args["valueId"] == {
        "commandClass": 102,
        "endpoint": 0,
        "property": "targetState",
    }

    # state doesn't change until currentState value update is received
    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    client.async_send_command.reset_mock()

    # Barrier sends an opening state
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 12,
            "args": {
                "commandClassName": "Barrier Operator",
                "commandClass": 102,
                "endpoint": 0,
                "property": "currentState",
                "newValue": 254,
                "prevValue": 0,
                "propertyName": "currentState",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == CoverState.OPENING

    # Barrier sends an opened state
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 12,
            "args": {
                "commandClassName": "Barrier Operator",
                "commandClass": 102,
                "endpoint": 0,
                "property": "currentState",
                "newValue": 255,
                "prevValue": 254,
                "propertyName": "currentState",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    # Barrier sends a closing state
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 12,
            "args": {
                "commandClassName": "Barrier Operator",
                "commandClass": 102,
                "endpoint": 0,
                "property": "currentState",
                "newValue": 252,
                "prevValue": 255,
                "propertyName": "currentState",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == CoverState.CLOSING

    # Barrier sends a closed state
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 12,
            "args": {
                "commandClassName": "Barrier Operator",
                "commandClass": 102,
                "endpoint": 0,
                "property": "currentState",
                "newValue": 0,
                "prevValue": 252,
                "propertyName": "currentState",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    # Barrier sends a stopped state
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 12,
            "args": {
                "commandClassName": "Barrier Operator",
                "commandClass": 102,
                "endpoint": 0,
                "property": "currentState",
                "newValue": 253,
                "prevValue": 252,
                "propertyName": "currentState",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state.state == STATE_UNKNOWN


async def test_motor_barrier_cover_no_primary_value(
    hass: HomeAssistant,
    client: MagicMock,
    gdc_zw062_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test the cover entity where primary value value is None."""
    node_state = replace_value_of_zwave_value(
        gdc_zw062_state,
        [
            ZwaveValueMatcher(
                property_=CURRENT_STATE_PROPERTY,
                command_class=CommandClass.BARRIER_OPERATOR,
            )
        ],
        None,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(GDC_COVER_ENTITY)
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.GARAGE
    )

    assert state.state == STATE_UNKNOWN
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes


async def test_fibaro_fgr222_shutter_cover_no_tilt(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr222_shutter_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test tilt function of the Fibaro Shutter devices with tilt value is None."""
    node_state = replace_value_of_zwave_value(
        fibaro_fgr222_shutter_state,
        [
            ZwaveValueMatcher(
                property_="fibaro",
                command_class=CommandClass.MANUFACTURER_PROPRIETARY,
                property_key="venetianBlindsTilt",
            ),
            ZwaveValueMatcher(
                property_=CURRENT_VALUE_PROPERTY,
                command_class=CommandClass.SWITCH_MULTILEVEL,
            ),
        ],
        None,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(FIBARO_FGR_222_SHUTTER_COVER_ENTITY)
    assert state
    assert state.state == STATE_UNKNOWN
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes


@pytest.mark.parametrize(
    ("operating_mode", "device_class"),
    [
        pytest.param(0, CoverDeviceClass.SHUTTER, id="roller_blind"),
        pytest.param(1, CoverDeviceClass.SHUTTER, id="roller_blind_positioning"),
        pytest.param(3, CoverDeviceClass.GATE, id="gate"),
        pytest.param(4, CoverDeviceClass.GATE, id="gate_positioning"),
    ],
)
async def test_fibaro_fgr222_shutter_cover_device_class(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr222_shutter_state: dict[str, Any],
    integration: MockConfigEntry,
    operating_mode: int,
    device_class: CoverDeviceClass,
) -> None:
    """Test Fibaro FGR-222 device class follows the operating mode."""
    node_state = replace_value_of_zwave_value(
        fibaro_fgr222_shutter_state,
        [
            ZwaveValueMatcher(
                property_=10,
                command_class=CommandClass.CONFIGURATION,
                endpoint=0,
            ),
        ],
        operating_mode,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(FIBARO_FGR_222_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == device_class
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes


async def test_fibaro_fgr222_venetian_blind_without_tilt_value(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr222_shutter_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test Fibaro FGR-222 in venetian blind mode without the proprietary tilt value."""
    node_state = copy.deepcopy(fibaro_fgr222_shutter_state)
    node_state["values"] = [
        value
        for value in node_state["values"]
        if value["commandClass"] != CommandClass.MANUFACTURER_PROPRIETARY
    ]
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(FIBARO_FGR_222_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes


@pytest.mark.parametrize("product_id", [0x0082, 0x0085])
async def test_shelly_wave_shutter_cover_venetian(
    hass: HomeAssistant,
    client: MagicMock,
    shelly_europe_ltd_qnsh_001p10_state: dict[str, Any],
    integration: MockConfigEntry,
    product_id: int,
) -> None:
    """Test Shelly Wave Shutter in venetian mode combines both endpoints."""
    node = Node(
        client, {**shelly_europe_ltd_qnsh_001p10_state, "productId": product_id}
    )
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids_count("cover") == 1
    state = hass.states.get("cover.wave_shutter")
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION in state.attributes


@pytest.mark.parametrize(
    ("operating_mode", "device_class"),
    [
        pytest.param(1, CoverDeviceClass.SHUTTER, id="roller_blind"),
        pytest.param(2, CoverDeviceClass.BLIND, id="venetian_blind"),
        pytest.param(4, CoverDeviceClass.GATE, id="gate"),
    ],
)
async def test_fibaro_fgr223_variant_single_cover(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr223_shutter_state: dict[str, Any],
    integration: MockConfigEntry,
    operating_mode: int,
    device_class: CoverDeviceClass,
) -> None:
    """Test Fibaro FGR-223 variants expose one cover for the slat endpoint."""
    node_state = replace_value_of_zwave_value(
        {**fibaro_fgr223_shutter_state, "productId": 0x3000},
        [
            ZwaveValueMatcher(
                property_=151,
                command_class=CommandClass.CONFIGURATION,
                endpoint=0,
            ),
        ],
        operating_mode,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids_count("cover") == 1
    state = hass.states.get(FIBARO_FGR_223_SHUTTER_COVER_ENTITY)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == device_class


@pytest.mark.parametrize("product_id", [0x0082, 0x0085])
@pytest.mark.parametrize(
    "operating_mode",
    [
        pytest.param(0, id="shutter"),
        pytest.param(2, id="manual_time"),
    ],
)
async def test_shelly_wave_shutter_cover_no_tilt(
    hass: HomeAssistant,
    client: MagicMock,
    shelly_europe_ltd_qnsh_001p10_state: dict[str, Any],
    integration: MockConfigEntry,
    operating_mode: int,
    product_id: int,
) -> None:
    """Test Shelly Wave Shutter operating modes without tilt."""
    shelly_europe_ltd_qnsh_001p10_state = {
        **shelly_europe_ltd_qnsh_001p10_state,
        "productId": product_id,
    }
    node_state = replace_value_of_zwave_value(
        shelly_europe_ltd_qnsh_001p10_state,
        [
            ZwaveValueMatcher(
                property_=71,
                command_class=CommandClass.CONFIGURATION,
                endpoint=0,
            ),
        ],
        operating_mode,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids_count("cover") == 1
    state = hass.states.get("cover.wave_shutter")
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.SHUTTER
    )
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes


@pytest.mark.parametrize(
    ("operating_mode", "device_class"),
    [
        pytest.param(1, CoverDeviceClass.SHUTTER, id="roller_blind"),
        pytest.param(3, CoverDeviceClass.GATE, id="gate_without_positioning"),
        pytest.param(4, CoverDeviceClass.GATE, id="gate_with_positioning"),
        pytest.param(5, CoverDeviceClass.SHUTTER, id="roller_blind_built_in_driver"),
        pytest.param(
            6, CoverDeviceClass.SHUTTER, id="roller_blind_built_in_driver_impulse"
        ),
    ],
)
async def test_fibaro_fgr223_shutter_cover_no_tilt(
    hass: HomeAssistant,
    client: MagicMock,
    fibaro_fgr223_shutter_state: dict[str, Any],
    integration: MockConfigEntry,
    operating_mode: int,
    device_class: CoverDeviceClass,
) -> None:
    """Test Fibaro Shutter operating modes without tilt."""
    node_state = replace_value_of_zwave_value(
        fibaro_fgr223_shutter_state,
        [
            ZwaveValueMatcher(
                property_=151,
                command_class=CommandClass.CONFIGURATION,
                endpoint=0,
            ),
        ],
        operating_mode,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(FIBARO_FGR_223_SHUTTER_COVER_ENTITY)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == device_class
    assert CoverEntityStateAttribute.CURRENT_POSITION in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes


def _rekey_window_covering_value(
    value: dict[str, Any], property_key: WindowCoveringPropertyKey
) -> dict[str, Any]:
    """Return a copy of a Window Covering value for another covering parameter."""
    value = copy.deepcopy(value)
    value["propertyKey"] = property_key
    value["metadata"]["ccSpecific"]["parameter"] = property_key
    return value


@pytest.mark.parametrize(
    ("property_key", "slat_property_keys", "device_class"),
    [
        pytest.param(
            WindowCoveringPropertyKey.OUTBOUND_BOTTOM,
            [],
            CoverDeviceClass.SHADE,
            id="outbound_bottom",
        ),
        pytest.param(
            WindowCoveringPropertyKey.INBOUND_TOP_BOTTOM,
            [],
            CoverDeviceClass.SHADE,
            id="inbound_top_bottom",
        ),
        pytest.param(
            WindowCoveringPropertyKey.OUTBOUND_LEFT,
            [],
            CoverDeviceClass.CURTAIN,
            id="outbound_left",
        ),
        pytest.param(
            WindowCoveringPropertyKey.INBOUND_LEFT_RIGHT,
            [],
            CoverDeviceClass.CURTAIN,
            id="inbound_left_right",
        ),
        pytest.param(
            WindowCoveringPropertyKey.OUTBOUND_BOTTOM,
            [WindowCoveringPropertyKey.HORIZONTAL_SLATS_ANGLE],
            CoverDeviceClass.BLIND,
            id="outbound_bottom_with_horizontal_slats",
        ),
        pytest.param(
            WindowCoveringPropertyKey.OUTBOUND_LEFT,
            [WindowCoveringPropertyKey.VERTICAL_SLATS_ANGLE],
            CoverDeviceClass.BLIND,
            id="outbound_left_with_vertical_slats",
        ),
    ],
)
async def test_window_covering_device_class(
    hass: HomeAssistant,
    client: MagicMock,
    window_covering_outbound_bottom_state: dict[str, Any],
    integration: MockConfigEntry,
    property_key: WindowCoveringPropertyKey,
    slat_property_keys: list[WindowCoveringPropertyKey],
    device_class: CoverDeviceClass,
) -> None:
    """Test the Window Covering device class follows the covering parameters."""
    node_state = copy.deepcopy(window_covering_outbound_bottom_state)
    covering_values = [
        value
        for value in node_state["values"]
        if value.get("commandClass") == CommandClass.WINDOW_COVERING
    ]
    node_state["values"] = [
        value for value in node_state["values"] if value not in covering_values
    ]
    node_state["values"].extend(
        _rekey_window_covering_value(value, key)
        for key in (property_key, *slat_property_keys)
        for value in covering_values
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    states = hass.states.async_all(COVER_DOMAIN)
    assert len(states) == 1
    assert states[0].attributes[EntityStateAttribute.DEVICE_CLASS] == device_class


@pytest.mark.parametrize(
    ("slat_property_key", "slat_property_key_name", "keep_cover", "features"),
    [
        pytest.param(
            WindowCoveringPropertyKey.HORIZONTAL_SLATS_ANGLE_NO_POSITION,
            "Horizontal Slats Angle (no position)",
            True,
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.SET_POSITION
            | CoverEntityFeature.STOP
            | CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.STOP_TILT,
            id="cover_with_slats",
        ),
        pytest.param(
            WindowCoveringPropertyKey.VERTICAL_SLATS_ANGLE_NO_POSITION,
            "Vertical Slats Angle (no position)",
            False,
            CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.STOP_TILT,
            id="slats_only",
        ),
    ],
)
@pytest.mark.parametrize(
    ("service", "level_change_property", "level_change_value"),
    [
        (CoverService.OPEN_TILT, "levelChangeUp", True),
        (CoverService.CLOSE_TILT, "levelChangeDown", True),
        (CoverService.STOP_TILT, "levelChangeUp", False),
    ],
)
async def test_window_covering_no_position_tilt(
    hass: HomeAssistant,
    client: MagicMock,
    window_covering_outbound_bottom_state: dict[str, Any],
    integration: MockConfigEntry,
    slat_property_key: WindowCoveringPropertyKey,
    slat_property_key_name: str,
    keep_cover: bool,
    features: CoverEntityFeature,
    service: CoverService,
    level_change_property: str,
    level_change_value: bool,
) -> None:
    """Test slats without position support are moved with level changes.

    Their target value is read-only, so writing it would fail. The slats are
    either the tilt of a cover or, when they are the node's only parameter, the
    primary value of a tilt-only cover.
    """
    node_state = copy.deepcopy(window_covering_outbound_bottom_state)
    cover_values = [
        value
        for value in node_state["values"]
        if value.get("commandClass") == CommandClass.WINDOW_COVERING
    ]
    slat_values = [
        _rekey_window_covering_value(value, slat_property_key) for value in cover_values
    ]
    for value in slat_values:
        value["propertyKeyName"] = slat_property_key_name
        if value["property"] == "targetValue":
            value["metadata"]["writeable"] = False
    if not keep_cover:
        node_state["values"] = [
            value for value in node_state["values"] if value not in cover_values
        ]
    node_state["values"].extend(slat_values)
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    states = hass.states.async_all(COVER_DOMAIN)
    assert len(states) == 1
    entity_id = states[0].entity_id
    # The tilt has no position to set, but can still be opened and closed
    assert states[0].attributes[EntityStateAttribute.SUPPORTED_FEATURES] == features
    client.async_send_command.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args == {
        "command": "node.set_value",
        "nodeId": node.node_id,
        "valueId": {
            "commandClass": CommandClass.WINDOW_COVERING,
            "endpoint": 0,
            "property": level_change_property,
            "propertyKey": slat_property_key,
        },
        "value": level_change_value,
    }


async def test_iblinds_v3_cover(
    hass: HomeAssistant,
    client: MagicMock,
    iblinds_v3: Node,
    integration: MockConfigEntry,
) -> None:
    """Test iBlinds v3 cover which uses Window Covering CC."""
    entity_id = "cover.blind_west_bed_1_horizontal_slats_angle"
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.BLIND
    # This device has no state because there is no position value
    assert state.state == STATE_UNKNOWN
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == (
        CoverEntityFeature.CLOSE_TILT
        | CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.SET_TILT_POSITION
        | CoverEntityFeature.STOP_TILT
    )
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION in state.attributes
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0
    # The open slat value 50 of the 0-99 scale reads back as 51
    assert state.attributes[CoverEntityCapabilityAttribute.OPEN_TILT_POSITION] == 51
    assert state.attributes[CoverEntityCapabilityAttribute.TILT_START_ANGLE] == -90
    assert state.attributes[CoverEntityCapabilityAttribute.TILT_END_ANGLE] == 90
    assert state.attributes[CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS] == [
        0,
        100,
    ]

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 131
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 106,
        "property": "targetValue",
        "propertyKey": 23,
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 131
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 106,
        "property": "targetValue",
        "propertyKey": 23,
    }
    assert args["value"] == 50

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.TILT_POSITION: 12},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 131
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 106,
        "property": "targetValue",
        "propertyKey": 23,
    }
    assert args["value"] == 12

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 131
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 106,
        "property": "levelChangeUp",
        "propertyKey": 23,
    }
    assert args["value"] is False

    client.async_send_command.reset_mock()


async def test_nice_ibt4zwave_cover(
    hass: HomeAssistant,
    client: MagicMock,
    nice_ibt4zwave: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Nice IBT4ZWAVE cover."""
    entity_id = "cover.portail"
    state = hass.states.get(entity_id)
    assert state
    # This device has no state because there is no position value
    assert state.state == CoverState.CLOSED
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == (
        CoverEntityFeature.CLOSE
        | CoverEntityFeature.OPEN
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.STOP
    )
    assert CoverEntityStateAttribute.CURRENT_POSITION in state.attributes
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.GATE

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 72
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 72
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 99

    client.async_send_command.reset_mock()


@pytest.mark.parametrize(
    ("slat_value", "sent_value"),
    [
        pytest.param(0, 50, id="closed_at_0"),
        pytest.param(99, 50, id="closed_at_99"),
        pytest.param(50, 0, id="open"),
    ],
)
async def test_iblinds_v3_toggle_tilt(
    hass: HomeAssistant,
    client: MagicMock,
    iblinds_v3: Node,
    integration: MockConfigEntry,
    slat_value: int,
    sent_value: int,
) -> None:
    """Test toggling the slats opens them at both closed ends."""
    entity_id = "cover.blind_west_bed_1_horizontal_slats_angle"
    iblinds_v3.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": 131,
                "args": {
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "currentValue",
                    "propertyKey": 23,
                    "newValue": slat_value,
                    "prevValue": 0,
                    "propertyName": "currentValue",
                    "propertyKeyName": "Horizontal Slats Angle",
                },
            },
        )
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    args = client.async_send_command.call_args[0][0]
    assert args["valueId"]["property"] == "targetValue"
    assert args["value"] == sent_value


async def test_window_covering_open_close(
    hass: HomeAssistant,
    client: MagicMock,
    window_covering_outbound_bottom: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Window Covering device open and close commands.

    A Window Covering device with position support
    should be able to open/close with the start/stop level change properties.
    """
    entity_id = "cover.node_2_outbound_bottom"
    state = hass.states.get(entity_id)

    # The entity has position support, but not tilt
    assert state
    assert CoverEntityStateAttribute.CURRENT_POSITION in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Test opening
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 106,
        "endpoint": 0,
        "property": "levelChangeUp",
        "propertyKey": 13,
    }
    assert args["value"] is True

    client.async_send_command.reset_mock()

    # Test stop after opening
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 106,
        "endpoint": 0,
        "property": "levelChangeUp",
        "propertyKey": 13,
    }
    assert args["value"] is False

    client.async_send_command.reset_mock()

    # Test closing
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 106,
        "endpoint": 0,
        "property": "levelChangeDown",
        "propertyKey": 13,
    }
    assert args["value"] is True

    client.async_send_command.reset_mock()

    # Test stop after closing
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 106,
        "endpoint": 0,
        "property": "levelChangeUp",
        "propertyKey": 13,
    }
    assert args["value"] is False

    client.async_send_command.reset_mock()


async def test_multilevel_switch_cover_moving_state_working(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test opening state with Supervision WORKING on Multilevel Switch cover."""
    node = chain_actuator_zws12
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # Simulate Supervision WORKING response
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.WORKING}
    }

    # Open cover - should set OPENING state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPENING

    # Simulate intermediate position update (still moving)
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 50,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPENING

    # Simulate targetValue update (driver sets this when command is sent)
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "targetValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "targetValue",
            },
        },
    )
    node.receive_event(event)

    # Simulate reaching target position
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 50,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN


async def test_multilevel_switch_cover_moving_state_closing(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test closing state with Supervision WORKING on Multilevel Switch cover."""
    node = chain_actuator_zws12

    # First set position to open
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    # Simulate Supervision WORKING response
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.WORKING}
    }

    # Close cover - should set CLOSING state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSING


async def test_multilevel_switch_cover_moving_state_success_no_moving(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that SUCCESS does not set moving state on Multilevel Switch cover."""
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # Default mock already returns status 255 (SUCCESS)

    # Open cover - SUCCESS means device already at target, no moving state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    # State should still be CLOSED since no value update has been received
    # and SUCCESS means the command completed immediately
    assert state.state == CoverState.CLOSED


async def test_multilevel_switch_cover_moving_state_unsupervised(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test SUCCESS_UNSUPERVISED sets moving state on Multilevel Switch cover."""
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # Simulate SUCCESS_UNSUPERVISED response
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.SUCCESS_UNSUPERVISED}
    }

    # Open cover - should set OPENING state optimistically
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPENING


async def test_multilevel_switch_cover_moving_state_stop_clears(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test stop_cover clears moving state on Multilevel Switch cover."""
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # Simulate WORKING response
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.WORKING}
    }

    # Open cover to set OPENING state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPENING

    # Reset to SUCCESS for stop command
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.SUCCESS}
    }

    # Stop cover - should clear opening state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    # Cover is still at position 0 (closed), so is_closed returns True
    assert state.state == CoverState.CLOSED


async def test_multilevel_switch_cover_moving_state_set_position(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test moving direction with set_cover_position on ML Switch."""
    node = chain_actuator_zws12

    # First set position to 50 (open)
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 50,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    # Simulate WORKING response
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.WORKING}
    }

    # Set position to 20 (closing direction)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY, CoverServiceArgument.POSITION: 20},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSING

    # Set position to 80 (opening direction)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY, CoverServiceArgument.POSITION: 80},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPENING


async def test_window_covering_cover_moving_state(
    hass: HomeAssistant,
    client: MagicMock,
    window_covering_outbound_bottom: Node,
    integration: MockConfigEntry,
) -> None:
    """Test moving state for Window Covering CC (StartLevelChange commands)."""
    node = window_covering_outbound_bottom
    entity_id = "cover.node_2_outbound_bottom"
    state = hass.states.get(entity_id)
    assert state

    # Default mock returns SUCCESS (255). For StartLevelChange,
    # SUCCESS means the device started moving.

    # Open cover - should set OPENING state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == CoverState.OPENING

    client.async_send_command.reset_mock()

    # Stop cover - should clear moving state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state not in (CoverState.OPENING, CoverState.CLOSING)

    client.async_send_command.reset_mock()

    # Close cover - should set CLOSING state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == CoverState.CLOSING

    # Simulate reaching target: currentValue matches targetValue
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Window Covering",
                "commandClass": 106,
                "endpoint": 0,
                "property": "targetValue",
                "propertyKey": 13,
                "newValue": 0,
                "prevValue": 52,
                "propertyName": "targetValue",
            },
        },
    )
    node.receive_event(event)

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Window Covering",
                "commandClass": 106,
                "endpoint": 0,
                "property": "currentValue",
                "propertyKey": 13,
                "newValue": 0,
                "prevValue": 52,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state.state == CoverState.CLOSED


async def test_multilevel_switch_cover_moving_state_none_result(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12: Node,
    integration: MockConfigEntry,
) -> None:
    """Test None result (asleep) doesn't set moving on ML Switch."""
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # Simulate None result (node asleep/command queued).
    # When node.async_send_command returns None, async_set_value returns None.
    client.async_send_command.return_value = None

    # Open cover - should NOT set OPENING state since result is None
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(
    "cc_version_data",
    [
        pytest.param({"ccVersion": 3}, id="v3"),
        pytest.param({}, id="unknown version"),
    ],
)
async def test_multilevel_switch_cover_v3_no_moving_state_supervised(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12_state: dict[str, Any],
    integration: MockConfigEntry,
    cc_version_data: dict[str, int],
) -> None:
    """Test v3 or unknown version ML Switch never sets OPENING/CLOSING with SV."""
    node_state = copy.deepcopy(chain_actuator_zws12_state)
    for value in node_state["values"]:
        if value["commandClass"] == CommandClass.SWITCH_MULTILEVEL:
            del value["ccVersion"]
            value.update(cc_version_data)
    client.driver.controller.receive_event(
        Event(
            type="node added",
            data={
                "source": "controller",
                "event": "node added",
                "node": node_state,
                "result": {},
            },
        )
    )
    await hass.async_block_till_done()
    node = client.driver.controller.nodes[node_state["nodeId"]]

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # WORKING result (Supervision CC) must NOT optimistically set OPENING
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.WORKING}
    }
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    # Position updates still work correctly.
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Switch",
                    "commandClass": CommandClass.SWITCH_MULTILEVEL,
                    "endpoint": 0,
                    "property": "currentValue",
                    "newValue": 99,
                    "prevValue": 0,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    # WORKING result must NOT optimistically set CLOSING
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Switch",
                    "commandClass": CommandClass.SWITCH_MULTILEVEL,
                    "endpoint": 0,
                    "property": "currentValue",
                    "newValue": 0,
                    "prevValue": 99,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    # SUCCESS result must NOT set OPENING
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.SUCCESS}
    }
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED


async def test_multilevel_switch_cover_v3_no_moving_state_unsupervised(
    hass: HomeAssistant,
    client: MagicMock,
    chain_actuator_zws12_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test v3 ML Switch never sets OPENING/CLOSING without SV."""
    node_state = copy.deepcopy(chain_actuator_zws12_state)
    for value in node_state["values"]:
        if value["commandClass"] == CommandClass.SWITCH_MULTILEVEL:
            value["ccVersion"] = 3
    client.driver.controller.receive_event(
        Event(
            type="node added",
            data={
                "source": "controller",
                "event": "node added",
                "node": node_state,
                "result": {},
            },
        )
    )
    await hass.async_block_till_done()
    node = client.driver.controller.nodes[node_state["nodeId"]]

    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state
    assert state.state == CoverState.CLOSED

    # SUCCESS_UNSUPERVISED must NOT set OPENING
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.SUCCESS_UNSUPERVISED}
    }
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    # Position updates still work correctly.
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Switch",
                    "commandClass": CommandClass.SWITCH_MULTILEVEL,
                    "endpoint": 0,
                    "property": "currentValue",
                    "newValue": 99,
                    "prevValue": 0,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    # SUCCESS_UNSUPERVISED must NOT set CLOSING
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY},
        blocking=True,
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.OPEN

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Switch",
                    "commandClass": CommandClass.SWITCH_MULTILEVEL,
                    "endpoint": 0,
                    "property": "currentValue",
                    "newValue": 0,
                    "prevValue": 99,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED

    # SUCCESS_UNSUPERVISED set_position must NOT set OPENING
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: WINDOW_COVER_ENTITY, CoverServiceArgument.POSITION: 50},
        blocking=True,
    )
    state = hass.states.get(WINDOW_COVER_ENTITY)
    assert state.state == CoverState.CLOSED


async def test_window_covering_cover_moving_state_position_support(
    hass: HomeAssistant,
    client: MagicMock,
    window_covering_outbound_bottom: Node,
    integration: MockConfigEntry,
) -> None:
    """Test moving state is only set when not already at the target endpoint."""
    node = window_covering_outbound_bottom
    entity_id = "cover.node_2_outbound_bottom"

    # Initial currentValue is 52 (mid-position). open_cover SHOULD set OPENING.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.OPENING

    # Clear moving state before next scenario.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    # Simulate device reaching fully open (raw Z-Wave value 99 → HA position 100%).
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "targetValue",
                    "propertyKey": 13,
                    "newValue": 99,
                    "prevValue": 52,
                    "propertyName": "targetValue",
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
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "currentValue",
                    "propertyKey": 13,
                    "newValue": 99,
                    "prevValue": 52,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.OPEN

    # Already fully open — open_cover must NOT set OPENING.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state not in (CoverState.OPENING, CoverState.CLOSING)

    # Fully open but not fully closed — close_cover SHOULD set CLOSING.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.CLOSING

    # Clear moving state before next scenario.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    # Simulate device reaching fully closed (raw Z-Wave value 0 → HA position 0%).
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "targetValue",
                    "propertyKey": 13,
                    "newValue": 0,
                    "prevValue": 99,
                    "propertyName": "targetValue",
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
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "currentValue",
                    "propertyKey": 13,
                    "newValue": 0,
                    "prevValue": 99,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.CLOSED

    # Already fully closed — close_cover must NOT set CLOSING.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state not in (CoverState.OPENING, CoverState.CLOSING)

    # From fully closed, open_cover SHOULD set OPENING (not at fully open endpoint).
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.OPENING

    # Simulate the device moving: targetValue arrives first (early report), then
    # currentValue catches up to halfway. Moving state must stay OPENING throughout.
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "targetValue",
                    "propertyKey": 13,
                    "newValue": 99,
                    "prevValue": 0,
                    "propertyName": "targetValue",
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
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "currentValue",
                    "propertyKey": 13,
                    "newValue": 52,
                    "prevValue": 0,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.OPENING

    # Reverse halfway: close_cover while mid-travel MUST set CLOSING (not at endpoint).
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.CLOSING

    # Simulate the device moving back down: targetValue=0 arrives first (early report),
    # then currentValue reaches halfway. Moving state must stay CLOSING throughout.
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "targetValue",
                    "propertyKey": 13,
                    "newValue": 0,
                    "prevValue": 99,
                    "propertyName": "targetValue",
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
                    "commandClassName": "Window Covering",
                    "commandClass": 106,
                    "endpoint": 0,
                    "property": "currentValue",
                    "propertyKey": 13,
                    "newValue": 52,
                    "prevValue": 99,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.CLOSING

    # Reverse halfway: open_cover while mid-travel MUST set OPENING (not at endpoint).
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == CoverState.OPENING


async def test_window_covering_cover_moving_state_no_position(
    hass: HomeAssistant,
    client: MagicMock,
    window_covering_outbound_bottom_no_position: Node,
    integration: MockConfigEntry,
) -> None:
    """Test moving state not set for Window Covering without position."""
    entity_id = "cover.node_2_outbound_bottom"

    # No SET_POSITION feature — open_cover must NOT set OPENING.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state not in (CoverState.OPENING, CoverState.CLOSING)

    # No SET_POSITION feature — close_cover must NOT set CLOSING.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state not in (CoverState.OPENING, CoverState.CLOSING)


async def test_window_covering_position_discovery(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    window_covering_outbound_bottom: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a Window Covering CC position value is discovered as a cover."""
    unique_id = (
        f"{client.driver.controller.home_id}.{window_covering_outbound_bottom.node_id}"
        f"-{CommandClass.WINDOW_COVERING}-0-{CURRENT_VALUE_PROPERTY}"
        f"-{WindowCoveringPropertyKey.OUTBOUND_BOTTOM}"
    )
    assert (
        entity_registry.async_get_entity_id(COVER_DOMAIN, DOMAIN, unique_id)
        == "cover.node_2_outbound_bottom"
    )


async def test_window_covering_position_and_slat_discovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    window_covering_outbound_bottom_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test the position value is primary on a node with position and slat values."""
    node_state = copy.deepcopy(window_covering_outbound_bottom_state)
    position_values = node_state["values"][:5]
    assert {value["commandClass"] for value in position_values} == {
        CommandClass.WINDOW_COVERING
    }
    node_state["values"].extend(
        _rekey_window_covering_value(
            value, WindowCoveringPropertyKey.HORIZONTAL_SLATS_ANGLE
        )
        for value in position_values
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    value_id_prefix = (
        f"{client.driver.controller.home_id}.{node.node_id}"
        f"-{CommandClass.WINDOW_COVERING}-0-{CURRENT_VALUE_PROPERTY}"
    )
    entity_id = entity_registry.async_get_entity_id(
        COVER_DOMAIN,
        DOMAIN,
        f"{value_id_prefix}-{WindowCoveringPropertyKey.OUTBOUND_BOTTOM}",
    )
    assert entity_id
    assert (
        entity_registry.async_get_entity_id(
            COVER_DOMAIN,
            DOMAIN,
            f"{value_id_prefix}-{WindowCoveringPropertyKey.HORIZONTAL_SLATS_ANGLE}",
        )
        is None
    )
    state = hass.states.get(entity_id)
    assert state
    supported_features = state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    assert supported_features & CoverEntityFeature.SET_POSITION
    assert supported_features & CoverEntityFeature.SET_TILT_POSITION


async def test_window_covering_slat_discovery(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    iblinds_v3: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a Window Covering CC slat value without position is discovered."""
    unique_id = (
        f"{client.driver.controller.home_id}.{iblinds_v3.node_id}"
        f"-{CommandClass.WINDOW_COVERING}-0-{CURRENT_VALUE_PROPERTY}"
        f"-{WindowCoveringPropertyKey.HORIZONTAL_SLATS_ANGLE}"
    )
    assert (
        entity_registry.async_get_entity_id(COVER_DOMAIN, DOMAIN, unique_id)
        == "cover.blind_west_bed_1_horizontal_slats_angle"
    )


@pytest.mark.parametrize(
    ("value_id_suffix", "entity_id"),
    [
        pytest.param(CURRENT_STATE_PROPERTY, GDC_COVER_ENTITY, id="current_state"),
        # targetState is only a required value of the barrier schema.
        pytest.param(TARGET_STATE_PROPERTY, None, id="target_state"),
    ],
)
async def test_motorized_barrier_discovery(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    gdc_zw062: Node,
    integration: MockConfigEntry,
    value_id_suffix: str,
    entity_id: str | None,
) -> None:
    """Test only the Barrier Operator CC current state is discovered as a cover."""
    unique_id = (
        f"{client.driver.controller.home_id}.{gdc_zw062.node_id}"
        f"-{CommandClass.BARRIER_OPERATOR}-0-{value_id_suffix}"
    )
    assert (
        entity_registry.async_get_entity_id(COVER_DOMAIN, DOMAIN, unique_id)
        == entity_id
    )


async def test_motorized_barrier_without_target_state(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    gdc_zw062_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test a Barrier Operator CC node without target state gets no cover."""
    node_state = copy.deepcopy(gdc_zw062_state)
    target_state_value = node_state["values"].pop(6)
    assert target_state_value["commandClass"] == CommandClass.BARRIER_OPERATOR
    assert target_state_value["property"] == TARGET_STATE_PROPERTY
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), config_entry_id=integration.entry_id
    )
    assert hass.states.async_all(COVER_DOMAIN) == []
