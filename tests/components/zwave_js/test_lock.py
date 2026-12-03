"""Test the Z-Wave JS lock platform."""

import copy
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from zwave_js_server.const import CommandClass
from zwave_js_server.const.command_class.lock import (
    ATTR_CODE_SLOT,
    ATTR_USERCODE,
    CURRENT_MODE_PROPERTY,
    LOCKED_PROPERTY,
)
from zwave_js_server.event import Event
from zwave_js_server.exceptions import FailedZWaveCommand, NotFoundError
from zwave_js_server.model.node import Node, NodeStatus

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.components.zwave_js.const import (
    DOMAIN,
    ZWaveJSService,
    ZWaveJSServiceArgument,
)
from homeassistant.components.zwave_js.helpers import ZwaveValueMatcher
from homeassistant.const import STATE_UNKNOWN, CommonServiceArgument, TargetKey
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er

from .common import SCHLAGE_BE469_LOCK_ENTITY, replace_value_of_zwave_value


async def test_door_lock(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a lock entity with door lock command class."""
    node = lock_schlage_be469
    state = hass.states.get(SCHLAGE_BE469_LOCK_ENTITY)

    assert state
    assert state.state == LockState.UNLOCKED

    # Test locking
    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 20
    assert args["valueId"] == {
        "commandClass": 98,
        "endpoint": 0,
        "property": "targetMode",
    }
    assert args["value"] == 255

    client.async_send_command.reset_mock()

    # Test locked update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 20,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "currentMode",
                "newValue": 255,
                "prevValue": 0,
                "propertyName": "currentMode",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(SCHLAGE_BE469_LOCK_ENTITY)
    assert state
    assert state.state == LockState.LOCKED

    client.async_send_command.reset_mock()

    # Test unlocking
    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 20
    assert args["valueId"] == {
        "commandClass": 98,
        "endpoint": 0,
        "property": "targetMode",
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test set usercode service
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_LOCK_USERCODE,
        {
            TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
            ATTR_CODE_SLOT: 1,
            ATTR_USERCODE: "1234",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 20
    assert args["valueId"] == {
        "commandClass": 99,
        "endpoint": 0,
        "property": "userCode",
        "propertyKey": 1,
    }
    assert args["value"] == "1234"

    client.async_send_command.reset_mock()

    # Test clear usercode
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.CLEAR_LOCK_USERCODE,
        {TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY, ATTR_CODE_SLOT: 1},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 20
    assert args["valueId"] == {
        "commandClass": 99,
        "endpoint": 0,
        "property": "userIdStatus",
        "propertyKey": 1,
    }
    assert args["value"] == 0

    client.async_send_command.reset_mock()

    # Test get usercode
    with patch(
        "homeassistant.components.zwave_js.lock.get_usercode",
        return_value={
            "code_slot": 1,
            "name": "test",
            "in_use": True,
            "usercode": "1234",
        },
    ) as mock_get_usercode:
        response = await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.GET_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
            },
            blocking=True,
            return_response=True,
        )
        mock_get_usercode.assert_called_once()
        args = mock_get_usercode.call_args[0]
        assert args[0].node_id == 20
        assert args[1] == 1
        assert response == {
            SCHLAGE_BE469_LOCK_ENTITY: {
                "1": {
                    "usercode": "1234",
                    "in_use": True,
                },
            }
        }

    # Test set configuration
    client.async_send_command.return_value = {
        "response": {"status": 1, "remainingDuration": "default"}
    }
    caplog.clear()
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_LOCK_CONFIGURATION,
        {
            TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
            ZWaveJSServiceArgument.OPERATION_TYPE: "timed",
            ZWaveJSServiceArgument.LOCK_TIMEOUT: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["nodeId"] == 20
    assert args["endpoint"] == 0
    assert args["args"] == [
        {
            "insideHandlesCanOpenDoorConfiguration": [True, True, True, True],
            "operationType": 2,
            "outsideHandlesCanOpenDoorConfiguration": [True, True, True, True],
            "lockTimeoutConfiguration": 1,
        }
    ]
    assert args["commandClass"] == 98
    assert args["methodName"] == "setConfiguration"
    assert "Result status" in caplog.text
    assert "remaining duration" in caplog.text
    assert "setting lock configuration" in caplog.text

    client.async_send_command.reset_mock()
    client.async_send_command_no_wait.reset_mock()
    caplog.clear()

    # Put node to sleep and validate that we don't wait for a return or log anything
    event = Event(
        "sleep",
        {
            "source": "node",
            "event": "sleep",
            "nodeId": node.node_id,
        },
    )
    node.receive_event(event)

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_LOCK_CONFIGURATION,
        {
            TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
            ZWaveJSServiceArgument.OPERATION_TYPE: "timed",
            ZWaveJSServiceArgument.LOCK_TIMEOUT: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 0
    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["nodeId"] == 20
    assert args["endpoint"] == 0
    assert args["args"] == [
        {
            "insideHandlesCanOpenDoorConfiguration": [True, True, True, True],
            "operationType": 2,
            "outsideHandlesCanOpenDoorConfiguration": [True, True, True, True],
            "lockTimeoutConfiguration": 1,
        }
    ]
    assert args["commandClass"] == 98
    assert args["methodName"] == "setConfiguration"
    assert "Result status" not in caplog.text
    assert "remaining duration" not in caplog.text
    assert "setting lock configuration" not in caplog.text

    # Mark node as alive
    event = Event(
        "alive",
        {
            "source": "node",
            "event": "alive",
            "nodeId": node.node_id,
        },
    )
    node.receive_event(event)

    client.async_send_command.side_effect = FailedZWaveCommand("test", 1, "test")
    # Test set usercode service error handling
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
                ATTR_USERCODE: "1234",
            },
            blocking=True,
        )

    # Test clear usercode service error handling
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.CLEAR_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
            },
            blocking=True,
        )

    # Test get usercode service error handling
    with (
        patch(
            "homeassistant.components.zwave_js.lock.get_usercode",
            side_effect=NotFoundError("usercode for code slot 1 not found"),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.GET_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
            },
            blocking=True,
            return_response=True,
        )

    client.async_send_command.reset_mock()

    event = Event(
        type="dead",
        data={
            "source": "node",
            "event": "dead",
            "nodeId": 20,
        },
    )
    node.receive_event(event)

    assert node.status == NodeStatus.DEAD
    state = hass.states.get(SCHLAGE_BE469_LOCK_ENTITY)
    assert state
    # The state should still be locked, even if the node is dead
    assert state.state == LockState.LOCKED


LOCK_CC_ONLY_ENTITY = "lock.shed_door_lock"


@pytest.fixture(name="lock_node")
def lock_node_fixture(request: pytest.FixtureRequest) -> Node:
    """Load the node fixture named by the test parameter."""
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize(
    ("lock_node", "entity_id", "unique_id_suffix"),
    [
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_ENTITY,
            "98-0-currentMode",
            id="schlage_be469",
        ),
        pytest.param(
            "lock_august_pro",
            "lock.august_smart_lock_pro_3rd_gen",
            "98-0-currentMode",
            id="august_pro",
        ),
        pytest.param(
            "lock_id_lock_as_id150",
            "lock.z_wave_module_for_id_lock_150_and_101",
            "98-0-currentMode",
            id="id_lock_as_id150",
        ),
        pytest.param(
            "lock_popp_electric_strike_lock_control",
            "lock.node_62",
            "98-0-currentMode",
            id="popp_electric_strike",
        ),
        # The node has both Door Lock CC and Lock CC values,
        # only the Door Lock CC value gets a lock entity.
        pytest.param(
            "lock_home_connect_620",
            "lock.shed_door_lock",
            "98-0-currentMode",
            id="home_connect_620",
        ),
        pytest.param(
            "lock_cc_only",
            LOCK_CC_ONLY_ENTITY,
            "118-0-locked",
            id="lock_cc_only",
        ),
    ],
    indirect=["lock_node"],
)
async def test_lock_entity_count(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    lock_node: Node,
    integration: MockConfigEntry,
    entity_id: str,
    unique_id_suffix: str,
) -> None:
    """Test each lock node gets exactly one lock entity."""
    entries = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == LOCK_DOMAIN
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.entity_id == entity_id
    assert entry.unique_id.endswith(f".{lock_node.node_id}-{unique_id_suffix}")
    assert entry.original_name == ""
    assert entry.entity_category is None
    assert entry.disabled_by is None
    assert hass.states.get(entity_id)


@pytest.fixture(name="lock_cc_only")
def lock_cc_only_fixture(
    client: MagicMock, lock_home_connect_620_state: dict[str, Any]
) -> Node:
    """Load the Home Connect 620 lock node with only its Lock CC values."""
    node_state = copy.deepcopy(lock_home_connect_620_state)
    node_state["values"] = [
        value
        for value in node_state["values"]
        if value["commandClass"] != CommandClass.DOOR_LOCK
    ]
    for endpoint in node_state["endpoints"]:
        endpoint["commandClasses"] = [
            command_class
            for command_class in endpoint["commandClasses"]
            if command_class["id"] != CommandClass.DOOR_LOCK
        ]
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


async def test_lock_cc_lock(
    hass: HomeAssistant,
    client: MagicMock,
    lock_cc_only: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a lock entity with lock command class."""
    node = lock_cc_only
    state = hass.states.get(LOCK_CC_ONLY_ENTITY)
    assert state
    assert state.state == LockState.LOCKED

    # Test unlocking
    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: LOCK_CC_ONLY_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "commandClass": CommandClass.LOCK,
        "endpoint": 0,
        "property": LOCKED_PROPERTY,
    }
    assert args["value"] is False

    client.async_send_command.reset_mock()

    # Test unlocked update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Lock",
                "commandClass": CommandClass.LOCK,
                "endpoint": 0,
                "property": LOCKED_PROPERTY,
                "newValue": False,
                "prevValue": True,
                "propertyName": LOCKED_PROPERTY,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(LOCK_CC_ONLY_ENTITY)
    assert state
    assert state.state == LockState.UNLOCKED

    # Test locking
    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: LOCK_CC_ONLY_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "commandClass": CommandClass.LOCK,
        "endpoint": 0,
        "property": LOCKED_PROPERTY,
    }
    assert args["value"] is True


async def test_door_lock_no_value(
    hass: HomeAssistant, client, lock_schlage_be469_state, integration
) -> None:
    """Test a lock entity with door lock command class that has no value for mode."""
    node_state = replace_value_of_zwave_value(
        lock_schlage_be469_state,
        [
            ZwaveValueMatcher(
                property_=CURRENT_MODE_PROPERTY,
                command_class=CommandClass.DOOR_LOCK,
            )
        ],
        None,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()
    state = hass.states.get(SCHLAGE_BE469_LOCK_ENTITY)
    assert state
    assert state.state == STATE_UNKNOWN


async def test_get_lock_usercode(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test get lock usercode returns cached values."""
    with patch(
        "homeassistant.components.zwave_js.lock.get_usercode",
        return_value={
            "code_slot": 1,
            "name": "test",
            "in_use": True,
            "usercode": "1234",
        },
    ) as mock_get_usercode:
        response = await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.GET_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
            },
            blocking=True,
            return_response=True,
        )
        mock_get_usercode.assert_called_once()
        args = mock_get_usercode.call_args[0]
        assert args[0].node_id == 20
        assert args[1] == 1
        assert response == {
            SCHLAGE_BE469_LOCK_ENTITY: {
                "1": {
                    "usercode": "1234",
                    "in_use": True,
                },
            }
        }


async def test_set_lock_usercode_error(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test set lock usercode service error handling."""
    client.async_send_command.side_effect = FailedZWaveCommand("test", 1, "test")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
                ATTR_USERCODE: "1234",
            },
            blocking=True,
        )

    assert str(exc_info.value) == (
        "Unable to set lock usercode on lock "
        f"{SCHLAGE_BE469_LOCK_ENTITY} code_slot 1: zwave_error: Z-Wave error 1 - test"
    )


async def test_clear_lock_usercode_error(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test clear lock usercode service error handling."""
    client.async_send_command.side_effect = FailedZWaveCommand("test", 1, "test")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.CLEAR_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
            },
            blocking=True,
        )

    assert str(exc_info.value) == (
        "Unable to clear lock usercode on lock "
        f"{SCHLAGE_BE469_LOCK_ENTITY} code_slot 1: zwave_error: Z-Wave error 1 - test"
    )


async def test_get_lock_usercode_error(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test get lock usercode error handling."""
    with (
        patch(
            "homeassistant.components.zwave_js.lock.get_usercode",
            side_effect=NotFoundError("usercode for code slot 1 not found"),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.GET_LOCK_USERCODE,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                ATTR_CODE_SLOT: 1,
            },
            blocking=True,
            return_response=True,
        )


async def test_get_all_lock_usercodes(
    hass: HomeAssistant,
    client,
    lock_schlage_be469,
    integration,
) -> None:
    """Test get all lock usercodes when no code_slot is provided."""
    with patch(
        "homeassistant.components.zwave_js.lock.get_usercodes",
        return_value=[
            {"code_slot": 1, "name": "one", "in_use": True, "usercode": "1234"},
            {"code_slot": 2, "name": "two", "in_use": False, "usercode": None},
        ],
    ) as mock_get_usercodes:
        response = await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.GET_LOCK_USERCODE,
            {TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY},
            blocking=True,
            return_response=True,
        )
        mock_get_usercodes.assert_called_once()
        assert response == {
            SCHLAGE_BE469_LOCK_ENTITY: {
                "1": {"usercode": "1234", "in_use": True},
                "2": {"usercode": None, "in_use": False},
            }
        }


@pytest.mark.parametrize(
    ("service", "service_data", "returns_response"),
    [
        pytest.param(
            ZWaveJSService.GET_LOCK_USERCODE,
            {ATTR_CODE_SLOT: 1},
            True,
            id="get_lock_usercode",
        ),
        pytest.param(
            ZWaveJSService.SET_LOCK_USERCODE,
            {ATTR_CODE_SLOT: 1, ATTR_USERCODE: "1234"},
            False,
            id="set_lock_usercode",
        ),
        pytest.param(
            ZWaveJSService.CLEAR_LOCK_USERCODE,
            {ATTR_CODE_SLOT: 1},
            False,
            id="clear_lock_usercode",
        ),
        pytest.param(
            ZWaveJSService.SET_LOCK_CONFIGURATION,
            {ZWaveJSServiceArgument.OPERATION_TYPE: "CONSTANT"},
            False,
            id="set_lock_configuration",
        ),
    ],
)
async def test_lock_management_services_require_admin(
    hass: HomeAssistant,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    hass_read_only_user: MockUser,
    service: str,
    service_data: dict[str, int | str],
    returns_response: bool,
) -> None:
    """Sensitive lock services reject non-admin users."""
    hass_read_only_user.mock_policy({"entities": {"all": {"control": True}}})

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                CommonServiceArgument.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
                **service_data,
            },
            blocking=True,
            return_response=returns_response,
            context=Context(user_id=hass_read_only_user.id),
        )
