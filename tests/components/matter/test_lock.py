"""Test Matter locks."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from chip.clusters import Objects as clusters
from chip.clusters.Objects import NullValue
from matter_server.client.models.node import MatterNode
from matter_server.common.errors import MatterError
from matter_server.common.models import EventType, MatterNodeEvent
import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lock import (
    LockEntityFeature,
    LockEntityStateAttribute,
    LockServiceArgument,
    LockState,
)
from homeassistant.components.matter.const import (
    CLEAR_ALL_INDEX,
    DOMAIN,
    MatterServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_UNKNOWN,
    CommonServiceArgument,
    Platform,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .common import (
    set_node_attribute,
    snapshot_matter_entities,
    trigger_subscription_callback,
)

# Feature map bits
_FEATURE_PIN = 1  # kPinCredential (bit 0)
_FEATURE_RFID = 2  # kRfidCredential (bit 1)
_FEATURE_FINGER = 4  # kFingerCredentials (bit 2)
_FEATURE_WDSCH = 16  # kWeekDayAccessSchedules (bit 4)
_FEATURE_YDSCH = 1024  # kYearDayAccessSchedules (bit 10)
_FEATURE_HDSCH = 2048  # kHolidaySchedules (bit 11)
_FEATURE_USR = 256  # kUser (bit 8)
_FEATURE_USR_PIN = _FEATURE_USR | _FEATURE_PIN  # 257
_FEATURE_USR_RFID = _FEATURE_USR | _FEATURE_RFID  # 258
_FEATURE_USR_PIN_RFID = _FEATURE_USR | _FEATURE_PIN | _FEATURE_RFID  # 259
_FEATURE_USR_FINGER = _FEATURE_USR | _FEATURE_FINGER  # 260
_FEATURE_USR_WDSCH = _FEATURE_USR | _FEATURE_WDSCH  # 272
_FEATURE_USR_YDSCH = _FEATURE_USR | _FEATURE_YDSCH  # 1280

# GetUser response for an index that holds no user
_EMPTY_USER_RESPONSE = {
    "userIndex": None,
    "userName": None,
    "userUniqueID": None,
    "userStatus": None,
    "userType": None,
    "credentialRule": None,
    "credentials": None,
    "nextUserIndex": None,
}


def _mock_get_user(matter_client: MagicMock, users: dict[int, dict[str, Any]]) -> None:
    """Answer GetUser commands from a user table keyed by user index."""

    async def send_device_command(**kwargs: Any) -> dict[str, Any]:
        return users.get(kwargs["command"].userIndex, _EMPTY_USER_RESPONSE)

    matter_client.send_device_command = AsyncMock(side_effect=send_device_command)


def _get_user_calls(node_id: int, indexes: Iterable[int]) -> list[call]:
    """Build the expected GetUser calls for the given user indexes."""
    return [
        call(
            node_id=node_id,
            endpoint_id=1,
            command=clusters.DoorLock.Commands.GetUser(userIndex=index),
        )
        for index in indexes
    ]


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.LOCK


@pytest.mark.usefixtures("matter_devices")
async def test_locks(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test locks."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.LOCK)


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test door lock."""
    await hass.services.async_call(
        "lock",
        "unlock",
        {
            "entity_id": "lock.mock_door_lock",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.UnlockDoor(),
        timed_request_timeout_ms=10000,
    )
    matter_client.send_device_command.reset_mock()

    await hass.services.async_call(
        "lock",
        "lock",
        {
            "entity_id": "lock.mock_door_lock",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.LockDoor(),
        timed_request_timeout_ms=10000,
    )
    matter_client.send_device_command.reset_mock()

    await hass.async_block_till_done()
    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == LockState.LOCKING

    set_node_attribute(matter_node, 1, 257, 0, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == LockState.UNLOCKED

    set_node_attribute(matter_node, 1, 257, 0, 2)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == LockState.UNLOCKED

    set_node_attribute(matter_node, 1, 257, 0, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == LockState.LOCKED

    set_node_attribute(matter_node, 1, 257, 0, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == STATE_UNKNOWN

    # test featuremap update
    set_node_attribute(matter_node, 1, 257, 65532, 4096)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("lock.mock_door_lock")
    assert state.attributes["supported_features"] & LockEntityFeature.OPEN

    # test handling of a node LockOperation event
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=2,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"operationSource": 3},
        ),
    )
    state = hass.states.get("lock.mock_door_lock")
    assert state.attributes[LockEntityStateAttribute.CHANGED_BY] == "Keypad"

    # test handling of a node DoorLockAlarm Jammed event
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=0,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"alarmCode": 0},
        ),
    )
    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == LockState.JAMMED

    # test the jammed state clears on a subsequent known lock state update
    set_node_attribute(matter_node, 1, 257, 0, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.state == LockState.LOCKED


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock_requires_pin(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test door lock with PINCode."""

    code = "1234567"

    # set RequirePINforRemoteOperation
    set_node_attribute(matter_node, 1, 257, 51, True)
    # set door state to unlocked
    set_node_attribute(matter_node, 1, 257, 0, 2)

    await trigger_subscription_callback(hass, matter_client)
    with pytest.raises(ServiceValidationError):
        # Lock door using invalid code format
        await hass.services.async_call(
            "lock",
            "lock",
            {"entity_id": "lock.mock_door_lock", LockServiceArgument.CODE: "1234"},
            blocking=True,
        )

    # Lock door using valid code
    await trigger_subscription_callback(hass, matter_client)
    await hass.services.async_call(
        "lock",
        "lock",
        {"entity_id": "lock.mock_door_lock", LockServiceArgument.CODE: code},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.LockDoor(code.encode()),
        timed_request_timeout_ms=10000,
    )

    # Lock door using default code
    default_code = "7654321"
    entity_registry.async_update_entity_options(
        "lock.mock_door_lock", "lock", {"default_code": default_code}
    )
    await trigger_subscription_callback(hass, matter_client)
    await hass.services.async_call(
        "lock",
        "lock",
        {"entity_id": "lock.mock_door_lock"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 2
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.LockDoor(default_code.encode()),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("door_state", "expected_exception", "expected_error", "expected_translation_key"),
    [
        pytest.param(
            clusters.DoorLock.Enums.DoorStateEnum.kDoorOpen,
            ServiceValidationError,
            "Close the door completely",
            "lock_failed_door_open",
            id="door_open",
        ),
        pytest.param(
            clusters.DoorLock.Enums.DoorStateEnum.kDoorClosed,
            HomeAssistantError,
            "Device communication failed",
            None,
            id="door_closed",
        ),
    ],
)
async def test_lock_failure_with_door_state(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    door_state: int,
    expected_exception: type[HomeAssistantError],
    expected_error: str,
    expected_translation_key: str | None,
) -> None:
    """Test a failed lock command reports the door state and does not stay locking."""
    # set LockState to unlocked and the door position sensor state
    set_node_attribute(matter_node, 1, 257, 0, 2)
    set_node_attribute(matter_node, 1, 257, 3, door_state)
    await trigger_subscription_callback(hass, matter_client)

    matter_client.send_device_command = AsyncMock(
        side_effect=MatterError("Device communication failed")
    )
    with pytest.raises(expected_exception, match=expected_error) as exc_info:
        await hass.services.async_call(
            "lock",
            "lock",
            {"entity_id": "lock.mock_door_lock"},
            blocking=True,
        )

    assert exc_info.value.translation_key == expected_translation_key
    assert hass.states.get("lock.mock_door_lock").state == LockState.UNLOCKED


@pytest.mark.parametrize("node_fixture", ["mock_door_lock_with_unbolt"])
async def test_lock_with_unbolt(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test door lock."""
    state = hass.states.get("lock.mock_door_lock_with_unbolt")
    assert state
    assert state.state == LockState.LOCKED
    assert state.attributes["supported_features"] & LockEntityFeature.OPEN
    # test unlock/unbolt
    await hass.services.async_call(
        "lock",
        "unlock",
        {
            "entity_id": "lock.mock_door_lock_with_unbolt",
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    # unlock should unbolt on a lock with unbolt feature
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.UnboltDoor(),
        timed_request_timeout_ms=10000,
    )
    matter_client.send_device_command.reset_mock()
    # test open / unlatch
    await hass.services.async_call(
        "lock",
        "open",
        {
            "entity_id": "lock.mock_door_lock_with_unbolt",
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.UnlockDoor(),
        timed_request_timeout_ms=10000,
    )

    await hass.async_block_till_done()
    state = hass.states.get("lock.mock_door_lock_with_unbolt")
    assert state
    assert state.state == LockState.OPENING

    set_node_attribute(matter_node, 1, 257, 0, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock_with_unbolt")
    assert state
    assert state.state == LockState.UNLOCKED

    set_node_attribute(matter_node, 1, 257, 0, 3)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("lock.mock_door_lock_with_unbolt")
    assert state
    assert state.state == LockState.OPEN


@pytest.mark.parametrize(
    ("node_fixture", "entity_id", "service"),
    [
        pytest.param("mock_door_lock", "lock.mock_door_lock", "unlock", id="unlock"),
        pytest.param(
            "mock_door_lock_with_unbolt",
            "lock.mock_door_lock_with_unbolt",
            "unlock",
            id="unbolt",
        ),
        pytest.param(
            "mock_door_lock_with_unbolt",
            "lock.mock_door_lock_with_unbolt",
            "open",
            id="open",
        ),
    ],
)
async def test_lock_command_failure_resets_optimistic_state(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    service: str,
) -> None:
    """Test a failed unlock or open command does not stay unlocking or opening."""
    # set LockState to locked
    set_node_attribute(matter_node, 1, 257, 0, 1)
    await trigger_subscription_callback(hass, matter_client)

    matter_client.send_device_command = AsyncMock(
        side_effect=MatterError("Device communication failed")
    )
    with pytest.raises(HomeAssistantError, match="Device communication failed"):
        await hass.services.async_call(
            "lock",
            service,
            {"entity_id": entity_id},
            blocking=True,
        )

    assert hass.states.get(entity_id).state == LockState.LOCKED


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock_operation_updates_changed_by(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test lock operation event updates changed_by with source."""
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=2,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"operationSource": 7, "lockOperationType": 1},
        ),
    )

    state = hass.states.get("lock.mock_door_lock")
    assert state
    assert state.attributes[LockEntityStateAttribute.CHANGED_BY] == "Remote"


# --- Entity service tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_set_lock_user_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_user entity service creates user."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {"userStatus": None},  # GetUser(1): empty slot
            None,  # SetUser: success
        ]
    )

    await hass.services.async_call(
        DOMAIN,
        "set_lock_user",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.USER_NAME: "TestUser",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    # Verify GetUser was called to find empty slot
    assert matter_client.send_device_command.call_args_list[0] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.GetUser(userIndex=1),
    )
    # Verify SetUser was called with kAdd operation
    set_user_cmd = matter_client.send_device_command.call_args_list[1]
    assert set_user_cmd == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetUser(
            operationType=clusters.DoorLock.Enums.DataOperationTypeEnum.kAdd,
            userIndex=1,
            userName="TestUser",
            userUniqueID=None,
            userStatus=clusters.DoorLock.Enums.UserStatusEnum.kOccupiedEnabled,
            userType=clusters.DoorLock.Enums.UserTypeEnum.kUnrestrictedUser,
            credentialRule=clusters.DoorLock.Enums.CredentialRuleEnum.kSingle,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_set_lock_user_update_existing(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_user service updates existing user."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {  # GetUser: existing user
                "userStatus": 1,
                "userName": "Old Name",
                "userUniqueID": 123,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
            },
            None,  # SetUser: modify
        ]
    )

    await hass.services.async_call(
        DOMAIN,
        "set_lock_user",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.USER_INDEX: 1,
            MatterServiceArgument.USER_NAME: "New Name",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    # Verify GetUser was called to check existing user
    assert matter_client.send_device_command.call_args_list[0] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.GetUser(userIndex=1),
    )
    # Verify SetUser was called with kModify, preserving existing values
    assert matter_client.send_device_command.call_args_list[1] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetUser(
            operationType=clusters.DoorLock.Enums.DataOperationTypeEnum.kModify,
            userIndex=1,
            userName="New Name",
            userUniqueID=123,
            userStatus=1,  # Preserved from existing user
            userType=0,  # Preserved from existing user
            credentialRule=0,  # Preserved from existing user
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_set_lock_user_no_available_slots(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_user when no user slots are available."""
    # All user slots are occupied
    matter_client.send_device_command = AsyncMock(
        return_value={"userStatus": 1}  # All slots occupied
    )

    with pytest.raises(ServiceValidationError, match="No available user slots"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_user",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.USER_NAME: "Test User",
            },
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_set_lock_user_empty_slot_error(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_user errors when updating non-existent user."""
    matter_client.send_device_command = AsyncMock(
        return_value={"userStatus": None}  # User doesn't exist
    )

    with pytest.raises(ServiceValidationError, match="is empty"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_user",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.USER_INDEX: 5,
                MatterServiceArgument.USER_NAME: "Test User",
            },
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_clear_lock_user_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_lock_user entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_lock_user",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.USER_INDEX: 1,
        },
        blocking=True,
    )

    # ClearUser handles credential cleanup per the Matter spec
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearUser(userIndex=1),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_info_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_info entity service returns capabilities."""
    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_info",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "supports_user_management": True,
        "supported_credential_types": ["pin"],
        "max_users": 10,
        "max_pin_users": 10,
        "max_rfid_users": 10,
        "max_credentials_per_user": 5,
        "min_pin_length": 6,
        "max_pin_length": 8,
        "min_rfid_length": 10,
        "max_rfid_length": 20,
        "supports_week_day_schedules": False,
        "max_week_day_schedules_per_user": None,
        "supports_year_day_schedules": False,
        "max_year_day_schedules_per_user": None,
        "supports_holiday_schedules": False,
        "max_holiday_schedules": None,
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users entity service returns users."""
    _mock_get_user(
        matter_client,
        {
            1: {
                "userIndex": 1,
                "userName": "Alice",
                "userUniqueID": None,
                "userStatus": 1,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "nextUserIndex": None,
            }
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, range(1, 11)
    )

    assert result["lock.mock_door_lock"] == {
        "max_users": 10,
        "users": [
            {
                "user_index": 1,
                "user_name": "Alice",
                "user_unique_id": None,
                "user_status": "occupied_enabled",
                "user_type": "unrestricted_user",
                "credential_rule": "single",
                "credentials": [],
                "creator_fabric_index": None,
                "last_modified_fabric_index": None,
                "next_user_index": None,
            }
        ],
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_service_on_lock_without_user_management(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test entity services on lock without USR feature raise error."""
    # Default door_lock fixture has featuremap=0, no USR support
    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_user",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.USER_NAME: "Test",
            },
            blocking=True,
        )

    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "clear_lock_user",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.USER_INDEX: 1,
            },
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_on_matter_node_event_filters_non_matching_events(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test that node events for different endpoints/clusters are filtered."""
    state = hass.states.get("lock.mock_door_lock")
    assert state is not None
    original_changed_by = state.attributes.get(LockEntityStateAttribute.CHANGED_BY)

    # Fire event for different endpoint - should be ignored
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=99,  # Different endpoint
            cluster_id=257,
            event_id=2,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"operationSource": 7},  # Remote source
        ),
    )

    # changed_by should not have changed
    state = hass.states.get("lock.mock_door_lock")
    assert (
        state.attributes.get(LockEntityStateAttribute.CHANGED_BY) == original_changed_by
    )

    # Fire event for different cluster - should also be ignored
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=999,  # Different cluster
            event_id=2,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"operationSource": 7},
        ),
    )

    state = hass.states.get("lock.mock_door_lock")
    assert (
        state.attributes.get(LockEntityStateAttribute.CHANGED_BY) == original_changed_by
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_iterates_with_next_index(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users uses nextUserIndex for efficient iteration."""
    _mock_get_user(
        matter_client,
        {
            1: {
                "userIndex": 1,
                "userStatus": 1,
                "userName": "User 1",
                "userUniqueID": None,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "nextUserIndex": 5,  # Next user at index 5
            },
            5: {
                "userIndex": 5,
                "userStatus": 1,
                "userName": "User 5",
                "userUniqueID": None,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "nextUserIndex": None,
            },
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    # Indexes 2 to 4 are skipped, and the null after index 5 ends the walk
    # because this lock has shown it reports the field
    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, [1, 5]
    )

    entity_result = result["lock.mock_door_lock"]
    assert entity_result == {
        "max_users": 10,
        "users": [
            {
                "user_index": 1,
                "user_name": "User 1",
                "user_unique_id": None,
                "user_status": "occupied_enabled",
                "user_type": "unrestricted_user",
                "credential_rule": "single",
                "credentials": [],
                "creator_fabric_index": None,
                "last_modified_fabric_index": None,
                "next_user_index": 5,
            },
            {
                "user_index": 5,
                "user_name": "User 5",
                "user_unique_id": None,
                "user_status": "occupied_enabled",
                "user_type": "unrestricted_user",
                "credential_rule": "single",
                "credentials": [],
                "creator_fabric_index": None,
                "last_modified_fabric_index": None,
                "next_user_index": None,
            },
        ],
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/51": True,  # RequirePINforRemoteOperation (attribute 51)
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_code_format_property_with_pin_required(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test code_format property returns regex when PIN is required."""
    state = hass.states.get("lock.mock_door_lock")
    assert state is not None
    # code_format should be set when RequirePINforRemoteOperation is True
    # The format should be a regex like ^\d{4,8}$
    code_format = state.attributes.get("code_format")
    assert code_format is not None
    assert "\\d" in code_format


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_scans_when_next_user_index_is_null(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users scans the table when nextUserIndex is always null."""
    _mock_get_user(
        matter_client,
        {
            3: {
                "userIndex": 3,
                "userName": "Alice",
                "userUniqueID": None,
                "userStatus": 1,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "nextUserIndex": None,
            }
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    # The whole table is walked, so the user past the empty first slot is found
    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, range(1, 11)
    )
    assert result["lock.mock_door_lock"] == {
        "max_users": 10,
        "users": [
            {
                "user_index": 3,
                "user_name": "Alice",
                "user_unique_id": None,
                "user_status": "occupied_enabled",
                "user_type": "unrestricted_user",
                "credential_rule": "single",
                "credentials": [],
                "creator_fabric_index": None,
                "last_modified_fabric_index": None,
                "next_user_index": None,
            }
        ],
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_follows_next_index_from_an_empty_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users jumps over an empty slot that reports a next index."""
    _mock_get_user(
        matter_client,
        {
            1: {**_EMPTY_USER_RESPONSE, "nextUserIndex": 3},
            3: {
                "userIndex": 3,
                "userName": "Alice",
                "userUniqueID": None,
                "userStatus": 1,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "nextUserIndex": None,
            },
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    # The empty slot points past itself, so the table is not scanned
    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, [1, 3]
    )
    users = result["lock.mock_door_lock"]["users"]
    assert [user["user_index"] for user in users] == [3]


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_next_user_index_loop_prevention(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users handles nextUserIndex <= current to prevent loops."""
    _mock_get_user(
        matter_client,
        {
            1: {
                "userIndex": 1,
                "userStatus": 1,
                "userName": "User 1",
                "userUniqueID": None,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "nextUserIndex": 1,  # Same as current - must not be followed
            }
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    # The walk moves on instead of querying index 1 again
    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, range(1, 11)
    )

    assert result is not None
    lock_users = result["lock.mock_door_lock"]
    assert len(lock_users["users"]) == 1


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_with_credentials(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users returns credential info for users."""
    pin_cred_type = clusters.DoorLock.Enums.CredentialTypeEnum.kPin
    _mock_get_user(
        matter_client,
        {
            1: {
                "userIndex": 1,
                "userStatus": 1,
                "userName": "User With PIN",
                "userUniqueID": 123,
                "userType": 0,
                "credentialRule": 0,
                "credentials": [
                    {"credentialType": pin_cred_type, "credentialIndex": 1},
                    {"credentialType": pin_cred_type, "credentialIndex": 2},
                ],
                "nextUserIndex": None,
            }
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, range(1, 11)
    )

    assert result["lock.mock_door_lock"] == {
        "max_users": 10,
        "users": [
            {
                "user_index": 1,
                "user_name": "User With PIN",
                "user_unique_id": 123,
                "user_status": "occupied_enabled",
                "user_type": "unrestricted_user",
                "credential_rule": "single",
                "credentials": [
                    {"type": "pin", "index": 1},
                    {"type": "pin", "index": 2},
                ],
                "creator_fabric_index": None,
                "last_modified_fabric_index": None,
                "next_user_index": None,
            }
        ],
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_with_nullvalue_credentials(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users handles NullValue credentials from Matter SDK."""
    _mock_get_user(
        matter_client,
        {
            1: {
                "userIndex": 1,
                "userStatus": 1,
                "userName": "User No Creds",
                "userUniqueID": 100,
                "userType": 0,
                "credentialRule": 0,
                "credentials": NullValue,
                "nextUserIndex": None,
            }
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    assert matter_client.send_device_command.call_args_list == _get_user_calls(
        matter_node.node_id, range(1, 11)
    )

    lock_users = result["lock.mock_door_lock"]
    assert len(lock_users["users"]) == 1
    user = lock_users["users"][0]
    assert user["user_index"] == 1
    assert user["user_name"] == "User No Creds"
    assert user["user_unique_id"] == 100
    assert user["credentials"] == []


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_users_with_fabric_indices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_users returns fabric indices and normalizes NullValue."""
    _mock_get_user(
        matter_client,
        {
            1: {
                "userIndex": 1,
                "userName": "HA User",
                "userUniqueID": None,
                "userStatus": 1,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "creatorFabricIndex": 3,
                "lastModifiedFabricIndex": NullValue,
                "nextUserIndex": 2,
            },
            2: {
                "userIndex": 2,
                "userName": "External User",
                "userUniqueID": None,
                "userStatus": 1,
                "userType": 0,
                "credentialRule": 0,
                "credentials": None,
                "creatorFabricIndex": NullValue,
                "lastModifiedFabricIndex": 5,
                "nextUserIndex": None,
            },
        },
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_users",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    users = result["lock.mock_door_lock"]["users"]
    assert len(users) == 2
    assert users[0]["creator_fabric_index"] == 3
    assert users[0]["last_modified_fabric_index"] is None
    assert users[1]["creator_fabric_index"] is None
    assert users[1]["last_modified_fabric_index"] == 5


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("service_name", "service_data", "return_response", "attributes"),
    [
        (
            "set_lock_user",
            {MatterServiceArgument.USER_NAME: "Test"},
            False,
            {"1/257/65532": _FEATURE_USR_PIN},
        ),
        (
            "clear_lock_user",
            {MatterServiceArgument.USER_INDEX: 1},
            False,
            {"1/257/65532": _FEATURE_USR_PIN},
        ),
        (
            "get_lock_users",
            {},
            True,
            {"1/257/65532": _FEATURE_USR_PIN},
        ),
        (
            "set_lock_credential",
            {
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "123456",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            True,
            {"1/257/65532": _FEATURE_USR_PIN},
        ),
        (
            "clear_lock_credential",
            {
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            False,
            {"1/257/65532": _FEATURE_USR_PIN},
        ),
        (
            "get_lock_credential_status",
            {
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            True,
            {"1/257/65532": _FEATURE_USR_PIN},
        ),
        pytest.param(
            "set_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "08:00:00",
                MatterServiceArgument.END_TIME: "17:00:00",
            },
            False,
            {"1/257/65532": _FEATURE_USR_WDSCH},
            id="set_week_day_schedule",
        ),
        pytest.param(
            "get_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            True,
            {"1/257/65532": _FEATURE_USR_WDSCH},
            id="get_week_day_schedule",
        ),
        pytest.param(
            "clear_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            False,
            {"1/257/65532": _FEATURE_USR_WDSCH},
            id="clear_week_day_schedule",
        ),
        pytest.param(
            "set_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
            },
            False,
            {"1/257/65532": _FEATURE_USR_YDSCH},
            id="set_year_day_schedule",
        ),
        pytest.param(
            "get_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            True,
            {"1/257/65532": _FEATURE_USR_YDSCH},
            id="get_year_day_schedule",
        ),
        pytest.param(
            "clear_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            False,
            {"1/257/65532": _FEATURE_USR_YDSCH},
            id="clear_year_day_schedule",
        ),
        pytest.param(
            "set_holiday_schedule",
            {
                MatterServiceArgument.HOLIDAY_INDEX: 1,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
                MatterServiceArgument.OPERATING_MODE: "vacation",
            },
            False,
            {"1/257/65532": _FEATURE_HDSCH},
            id="set_holiday_schedule",
        ),
        pytest.param(
            "get_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 1},
            True,
            {"1/257/65532": _FEATURE_HDSCH},
            id="get_holiday_schedule",
        ),
        pytest.param(
            "clear_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 1},
            False,
            {"1/257/65532": _FEATURE_HDSCH},
            id="clear_holiday_schedule",
        ),
    ],
)
async def test_matter_error_converted_to_home_assistant_error(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service_name: str,
    service_data: dict[str, Any],
    return_response: bool,
) -> None:
    """Test that MatterError from helpers is converted to HomeAssistantError."""
    # Simulate a MatterError from the device command
    matter_client.send_device_command = AsyncMock(
        side_effect=MatterError("Device communication failed")
    )

    with pytest.raises(HomeAssistantError, match="Device communication failed"):
        await hass.services.async_call(
            DOMAIN,
            service_name,
            {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock", **service_data},
            blocking=True,
            return_response=return_response,
        )

    # Verify a command was attempted before the error
    assert matter_client.send_device_command.call_count >= 1


# --- Credential service tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
@pytest.mark.parametrize(
    "credential_data",
    [
        pytest.param("1234", id="string"),
        # A template rendering a digit only PIN hands over an int
        pytest.param(1234, id="int"),
    ],
)
async def test_set_lock_credential_pin(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    credential_data: str | int,
) -> None:
    """Test set_lock_credential with PIN type."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus: slot occupied -> kModify
            {"credentialExists": True, "userIndex": 1, "nextCredentialIndex": 2},
            # SetCredential response
            {"status": 0, "userIndex": 1, "nextCredentialIndex": 2},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_DATA: credential_data,
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_index": 1,
        "user_index": 1,
        "next_credential_index": 2,
    }

    assert matter_client.send_device_command.call_count == 2
    # Verify GetCredentialStatus was called first
    assert matter_client.send_device_command.call_args_list[0] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.GetCredentialStatus(
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kPin,
                credentialIndex=1,
            ),
        ),
    )
    # Verify SetCredential was called with kModify (occupied slot)
    assert matter_client.send_device_command.call_args_list[1] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetCredential(
            operationType=clusters.DoorLock.Enums.DataOperationTypeEnum.kModify,
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kPin,
                credentialIndex=1,
            ),
            credentialData=b"1234",
            userIndex=None,
            userStatus=None,
            userType=None,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/18": 3,  # NumberOfPINUsersSupported
            "1/257/28": 2,  # NumberOfCredentialsSupportedPerUser (must NOT be used)
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_auto_find_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential auto-finds first available PIN slot."""
    # Place the empty slot at index 3 (the last position within
    # NumberOfPINUsersSupported=3) so the test would fail if the code
    # used NumberOfCredentialsSupportedPerUser=2 instead.
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus(1): occupied
            {"credentialExists": True, "userIndex": 1, "nextCredentialIndex": 2},
            # GetCredentialStatus(2): occupied
            {"credentialExists": True, "userIndex": 2, "nextCredentialIndex": 3},
            # GetCredentialStatus(3): empty — found at the bound limit
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": None,
            },
            # SetCredential response
            {"status": 0, "userIndex": 1, "nextCredentialIndex": None},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_DATA: "5678",
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_index": 3,
        "user_index": 1,
        "next_credential_index": None,
    }

    # 3 GetCredentialStatus calls + 1 SetCredential = 4 total
    assert matter_client.send_device_command.call_count == 4
    # Verify SetCredential was called with kAdd for the empty slot at index 3
    set_cred_cmd = matter_client.send_device_command.call_args_list[3]
    assert (
        set_cred_cmd.kwargs["command"].operationType
        == clusters.DoorLock.Enums.DataOperationTypeEnum.kAdd
    )
    assert set_cred_cmd.kwargs["command"].credential.credentialIndex == 3


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_with_user_index(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential passes user_index to command."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus: empty slot
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": 2,
            },
            # SetCredential response
            {"status": 0, "userIndex": 3, "nextCredentialIndex": 2},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_DATA: "1234",
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 3,
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_index": 1,
        "user_index": 3,
        "next_credential_index": 2,
    }

    # Verify user_index was passed in SetCredential command
    set_cred_call = matter_client.send_device_command.call_args_list[1]
    assert set_cred_call.kwargs["command"].userIndex == 3


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_invalid_pin_too_short(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects PIN that is too short."""
    with pytest.raises(ServiceValidationError, match="PIN length must be between"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "12",  # Too short (min 4)
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_invalid_pin_non_digit(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects non-digit PIN."""
    with pytest.raises(ServiceValidationError, match="PIN must contain only digits"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "abcd",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR}])
async def test_set_lock_credential_unsupported_type(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects unsupported credential type."""
    # USR feature set but no PIN credential feature
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "1234",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_status_failure(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential raises error on non-success status."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus: empty
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": 2,
            },
            # SetCredential response with duplicate status
            {"status": 2, "userIndex": None, "nextCredentialIndex": None},
        ]
    )

    with pytest.raises(HomeAssistantError, match="duplicate"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "1234",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/18": 3,  # NumberOfPINUsersSupported
            "1/257/28": 5,  # NumberOfCredentialsSupportedPerUser (should NOT be used)
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_no_available_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential raises error when all slots are full."""
    # All GetCredentialStatus calls return occupied
    matter_client.send_device_command = AsyncMock(
        return_value={
            "credentialExists": True,
            "userIndex": 1,
            "nextCredentialIndex": None,
        }
    )

    with pytest.raises(ServiceValidationError, match="No available credential slots"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "1234",
            },
            blocking=True,
            return_response=True,
        )

    # Verify it iterated over NumberOfPINUsersSupported (3), not
    # NumberOfCredentialsSupportedPerUser (5)
    assert matter_client.send_device_command.call_count == 3
    pin_type = clusters.DoorLock.Enums.CredentialTypeEnum.kPin
    for idx in range(3):
        assert matter_client.send_device_command.call_args_list[idx] == call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.DoorLock.Commands.GetCredentialStatus(
                credential=clusters.DoorLock.Structs.CredentialStruct(
                    credentialType=pin_type,
                    credentialIndex=idx + 1,
                ),
            ),
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/18": None,  # NumberOfPINUsersSupported not available
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_auto_find_defaults_to_five(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential falls back to 5 slots when capacity is None."""
    # All GetCredentialStatus calls return occupied
    matter_client.send_device_command = AsyncMock(
        return_value={
            "credentialExists": True,
            "userIndex": 1,
            "nextCredentialIndex": None,
        }
    )

    with pytest.raises(ServiceValidationError, match="No available credential slots"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "1234",
            },
            blocking=True,
            return_response=True,
        )

    # With NumberOfPINUsersSupported=None, falls back to default of 5
    assert matter_client.send_device_command.call_count == 5
    pin_type = clusters.DoorLock.Enums.CredentialTypeEnum.kPin
    for idx in range(5):
        assert matter_client.send_device_command.call_args_list[idx] == call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.DoorLock.Commands.GetCredentialStatus(
                credential=clusters.DoorLock.Structs.CredentialStruct(
                    credentialType=pin_type,
                    credentialIndex=idx + 1,
                ),
            ),
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_clear_lock_credential(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_lock_credential sends ClearCredential command."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearCredential(
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kPin,
                credentialIndex=1,
            ),
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_credential_status(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_credential_status returns credential info."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "credentialExists": True,
            "userIndex": 2,
            "nextCredentialIndex": 3,
        }
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_credential_status",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.GetCredentialStatus(
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kPin,
                credentialIndex=1,
            ),
        ),
    )
    assert result["lock.mock_door_lock"] == {
        "credential_exists": True,
        "user_index": 2,
        "creator_fabric_index": None,
        "last_modified_fabric_index": None,
        "next_credential_index": 3,
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_get_lock_credential_status_empty_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_credential_status for empty slot."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "credentialExists": False,
            "userIndex": None,
            "nextCredentialIndex": None,
        }
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_credential_status",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_INDEX: 5,
        },
        blocking=True,
        return_response=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.GetCredentialStatus(
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kPin,
                credentialIndex=5,
            ),
        ),
    )

    assert result["lock.mock_door_lock"] == {
        "credential_exists": False,
        "user_index": None,
        "creator_fabric_index": None,
        "last_modified_fabric_index": None,
        "next_credential_index": None,
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
@pytest.mark.parametrize(
    ("creator", "last_modified", "expected_creator", "expected_last_modified"),
    [
        (3, NullValue, 3, None),
        (NullValue, 2, None, 2),
    ],
)
async def test_get_lock_credential_status_with_fabric_indices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    creator: int,
    last_modified: int,
    expected_creator: int | None,
    expected_last_modified: int | None,
) -> None:
    """Test get_lock_credential_status returns fabric indices."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "credentialExists": True,
            "userIndex": 2,
            "creatorFabricIndex": creator,
            "lastModifiedFabricIndex": last_modified,
            "nextCredentialIndex": 5,
        }
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_credential_status",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_exists": True,
        "user_index": 2,
        "creator_fabric_index": expected_creator,
        "last_modified_fabric_index": expected_last_modified,
        "next_credential_index": 5,
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_credential_services_without_usr_feature(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test credential services raise error without USR feature."""
    # Default door_lock fixture has featuremap=0, no USR support
    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "1234",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )

    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "clear_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
        )

    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            "get_lock_credential_status",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


# --- RFID credential tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_RFID,
            "1/257/26": 4,  # MinRFIDCodeLength
            "1/257/25": 20,  # MaxRFIDCodeLength
        }
    ],
)
async def test_set_lock_credential_rfid(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential with RFID type using hex data."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus: empty slot
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": 2,
            },
            # SetCredential response
            {"status": 0, "userIndex": 1, "nextCredentialIndex": 2},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
            MatterServiceArgument.CREDENTIAL_DATA: "AABBCCDD",
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_index": 1,
        "user_index": 1,
        "next_credential_index": 2,
    }

    assert matter_client.send_device_command.call_count == 2
    # Verify SetCredential was called with RFID type and hex-decoded bytes
    assert matter_client.send_device_command.call_args_list[1] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetCredential(
            operationType=clusters.DoorLock.Enums.DataOperationTypeEnum.kAdd,
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kRfid,
                credentialIndex=1,
            ),
            credentialData=bytes.fromhex("AABBCCDD"),
            userIndex=None,
            userStatus=None,
            userType=None,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_RFID,
            "1/257/19": 3,  # NumberOfRFIDUsersSupported
            "1/257/28": 2,  # NumberOfCredentialsSupportedPerUser (must NOT be used)
            "1/257/26": 4,  # MinRFIDCodeLength
            "1/257/25": 20,  # MaxRFIDCodeLength
        }
    ],
)
async def test_set_lock_credential_rfid_auto_find_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential auto-finds RFID slot."""
    # Place the empty slot at index 3 (the last position within
    # NumberOfRFIDUsersSupported=3) so the test would fail if the code
    # used a smaller bound like NumberOfCredentialsSupportedPerUser=2
    # or stopped iterating too early.
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus(1): occupied
            {"credentialExists": True, "userIndex": 1, "nextCredentialIndex": 2},
            # GetCredentialStatus(2): occupied
            {"credentialExists": True, "userIndex": 2, "nextCredentialIndex": 3},
            # GetCredentialStatus(3): empty — found at the bound limit
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": None,
            },
            # SetCredential response
            {"status": 0, "userIndex": 1, "nextCredentialIndex": None},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
            MatterServiceArgument.CREDENTIAL_DATA: "AABBCCDD",
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_index": 3,
        "user_index": 1,
        "next_credential_index": None,
    }

    # 3 GetCredentialStatus calls + 1 SetCredential = 4 total
    assert matter_client.send_device_command.call_count == 4
    # Verify SetCredential was called with kAdd for the empty slot at index 3
    set_cred_cmd = matter_client.send_device_command.call_args_list[3]
    assert (
        set_cred_cmd.kwargs["command"].operationType
        == clusters.DoorLock.Enums.DataOperationTypeEnum.kAdd
    )
    assert set_cred_cmd.kwargs["command"].credential.credentialIndex == 3
    assert (
        set_cred_cmd.kwargs["command"].credential.credentialType
        == clusters.DoorLock.Enums.CredentialTypeEnum.kRfid
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_RFID,
            "1/257/19": 3,  # NumberOfRFIDUsersSupported
            "1/257/28": 5,  # NumberOfCredentialsSupportedPerUser (should NOT be used)
            "1/257/26": 4,  # MinRFIDCodeLength
            "1/257/25": 20,  # MaxRFIDCodeLength
        }
    ],
)
async def test_set_lock_credential_rfid_no_available_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential RFID raises error when all slots are full."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "credentialExists": True,
            "userIndex": 1,
            "nextCredentialIndex": None,
        }
    )

    with pytest.raises(ServiceValidationError, match="No available credential slots"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
                MatterServiceArgument.CREDENTIAL_DATA: "AABBCCDD",
            },
            blocking=True,
            return_response=True,
        )

    # Verify it iterated over NumberOfRFIDUsersSupported (3), not
    # NumberOfCredentialsSupportedPerUser (5)
    assert matter_client.send_device_command.call_count == 3
    rfid_type = clusters.DoorLock.Enums.CredentialTypeEnum.kRfid
    for idx in range(3):
        assert matter_client.send_device_command.call_args_list[idx] == call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.DoorLock.Commands.GetCredentialStatus(
                credential=clusters.DoorLock.Structs.CredentialStruct(
                    credentialType=rfid_type,
                    credentialIndex=idx + 1,
                ),
            ),
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_FINGER,
            "1/257/17": 3,  # NumberOfTotalUsersSupported (fallback for biometrics)
            "1/257/18": 10,  # NumberOfPINUsersSupported (should NOT be used)
            "1/257/28": 2,  # NumberOfCredentialsSupportedPerUser (should NOT be used)
        }
    ],
)
async def test_set_lock_credential_fingerprint_auto_find_slot(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential auto-finds fingerprint slot."""
    # Place the empty slot at index 3 (the last position within
    # NumberOfTotalUsersSupported=3) so the test would fail if the code
    # used NumberOfPINUsersSupported (10) or NumberOfCredentialsSupportedPerUser (2).
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus(1): occupied
            {"credentialExists": True, "userIndex": 1, "nextCredentialIndex": 2},
            # GetCredentialStatus(2): occupied
            {"credentialExists": True, "userIndex": 2, "nextCredentialIndex": 3},
            # GetCredentialStatus(3): empty — found at the bound limit
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": None,
            },
            # SetCredential response
            {"status": 0, "userIndex": 1, "nextCredentialIndex": None},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "fingerprint",
            MatterServiceArgument.CREDENTIAL_DATA: "AABBCCDD",
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "credential_index": 3,
        "user_index": 1,
        "next_credential_index": None,
    }

    # 3 GetCredentialStatus calls + 1 SetCredential = 4 total
    assert matter_client.send_device_command.call_count == 4
    # Verify SetCredential was called with kAdd for the empty slot at index 3
    set_cred_cmd = matter_client.send_device_command.call_args_list[3]
    assert (
        set_cred_cmd.kwargs["command"].operationType
        == clusters.DoorLock.Enums.DataOperationTypeEnum.kAdd
    )
    assert set_cred_cmd.kwargs["command"].credential.credentialIndex == 3
    assert (
        set_cred_cmd.kwargs["command"].credential.credentialType
        == clusters.DoorLock.Enums.CredentialTypeEnum.kFingerprint
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_RFID,
            "1/257/26": 4,  # MinRFIDCodeLength
            "1/257/25": 20,  # MaxRFIDCodeLength
        }
    ],
)
async def test_set_lock_credential_rfid_invalid_hex(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects invalid hex RFID data."""
    with pytest.raises(
        ServiceValidationError, match="RFID data must be valid hexadecimal"
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
                MatterServiceArgument.CREDENTIAL_DATA: "ZZZZ",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_RFID,
            "1/257/26": 4,  # MinRFIDCodeLength (bytes)
            "1/257/25": 20,  # MaxRFIDCodeLength (bytes)
        }
    ],
)
async def test_set_lock_credential_rfid_too_short(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects RFID data below min byte length."""
    # "AABB" = 2 bytes, min is 4
    with pytest.raises(
        ServiceValidationError, match="RFID data length must be between"
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
                MatterServiceArgument.CREDENTIAL_DATA: "AABB",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_RFID,
            "1/257/26": 4,  # MinRFIDCodeLength (bytes)
            "1/257/25": 6,  # MaxRFIDCodeLength (bytes)
        }
    ],
)
async def test_set_lock_credential_rfid_too_long(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects RFID data above max byte length."""
    # "AABBCCDDEEFF0011" = 8 bytes, max is 6
    with pytest.raises(
        ServiceValidationError, match="RFID data length must be between"
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
                MatterServiceArgument.CREDENTIAL_DATA: "AABBCCDDEEFF0011",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_RFID}])
async def test_clear_lock_credential_rfid(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_lock_credential with RFID type."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "rfid",
            MatterServiceArgument.CREDENTIAL_INDEX: 3,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearCredential(
            credential=clusters.DoorLock.Structs.CredentialStruct(
                credentialType=clusters.DoorLock.Enums.CredentialTypeEnum.kRfid,
                credentialIndex=3,
            ),
        ),
        timed_request_timeout_ms=10000,
    )


# --- CLEAR_ALL_INDEX tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_clear_lock_user_clear_all(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_lock_user with CLEAR_ALL_INDEX clears all users."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_lock_user",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.USER_INDEX: CLEAR_ALL_INDEX,
        },
        blocking=True,
    )

    # ClearUser handles credential cleanup per the Matter spec
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearUser(userIndex=CLEAR_ALL_INDEX),
        timed_request_timeout_ms=10000,
    )


# --- SetCredential status code tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
@pytest.mark.parametrize(
    ("status_code", "expected_match"),
    [
        (1, "failure"),  # kFailure
        (3, "occupied"),  # kOccupied
        (99, "unknown\\(99\\)"),  # Unknown status code
    ],
)
async def test_set_lock_credential_status_codes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    status_code: int,
    expected_match: str,
) -> None:
    """Test set_lock_credential raises error for non-success status codes."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            # GetCredentialStatus: empty
            {
                "credentialExists": False,
                "userIndex": None,
                "nextCredentialIndex": 2,
            },
            # SetCredential response with non-success status
            {"status": status_code, "userIndex": None, "nextCredentialIndex": None},
        ]
    )

    with pytest.raises(HomeAssistantError, match=expected_match):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "1234",
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


# --- Node event edge case tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock_operation_event_missing_operation_source(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test LockOperation event with missing operationSource uses Unknown."""
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=2,  # LockOperation
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={},  # No operationSource key
        ),
    )

    state = hass.states.get("lock.mock_door_lock")
    assert state.attributes[LockEntityStateAttribute.CHANGED_BY] == "Unknown"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock_operation_event_null_data(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test LockOperation event with None data uses Unknown."""
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=2,  # LockOperation
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data=None,
        ),
    )

    state = hass.states.get("lock.mock_door_lock")
    assert state.attributes[LockEntityStateAttribute.CHANGED_BY] == "Unknown"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock_operation_event_unknown_source(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test LockOperation event with unknown operationSource value."""
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=2,  # LockOperation
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"operationSource": 999},  # Unknown source
        ),
    )

    state = hass.states.get("lock.mock_door_lock")
    assert state.attributes[LockEntityStateAttribute.CHANGED_BY] == "Unknown"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_non_lock_operation_event_ignored(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test non-LockOperation events on the DoorLock cluster are ignored."""
    state = hass.states.get("lock.mock_door_lock")
    original_changed_by = state.attributes.get(LockEntityStateAttribute.CHANGED_BY)

    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=99,  # Not LockOperation (event_id=2)
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"operationSource": 7},
        ),
    )

    state = hass.states.get("lock.mock_door_lock")
    assert (
        state.attributes.get(LockEntityStateAttribute.CHANGED_BY) == original_changed_by
    )


# --- get_lock_info edge case tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_get_lock_info_without_usr_feature(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_info on lock without USR returns None for capacity fields."""
    # Default mock_door_lock has featuremap=0 (no USR)
    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_info",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"] == {
        "supports_user_management": False,
        "supported_credential_types": [],
        "max_users": None,
        "max_pin_users": None,
        "max_rfid_users": None,
        "max_credentials_per_user": None,
        "min_pin_length": None,
        "max_pin_length": None,
        "min_rfid_length": None,
        "max_rfid_length": None,
        "supports_week_day_schedules": False,
        "max_week_day_schedules_per_user": None,
        "supports_year_day_schedules": False,
        "max_year_day_schedules_per_user": None,
        "supports_holiday_schedules": False,
        "max_holiday_schedules": None,
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN_RFID}])
async def test_get_lock_info_with_multiple_credential_types(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_info reports multiple supported credential types."""
    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_info",
        {CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    info = result["lock.mock_door_lock"]
    assert info["supports_user_management"] is True
    assert "pin" in info["supported_credential_types"]
    assert "rfid" in info["supported_credential_types"]


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [{"1/257/65532": _FEATURE_USR | _FEATURE_WDSCH | _FEATURE_YDSCH | _FEATURE_HDSCH}],
)
async def test_get_lock_info_with_schedule_capacities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_lock_info reports schedule support and capacities."""
    result = await hass.services.async_call(
        DOMAIN,
        "get_lock_info",
        {ATTR_ENTITY_ID: "lock.mock_door_lock"},
        blocking=True,
        return_response=True,
    )

    info = result["lock.mock_door_lock"]
    assert info["supports_week_day_schedules"] is True
    assert info["max_week_day_schedules_per_user"] == 10
    assert info["supports_year_day_schedules"] is True
    assert info["max_year_day_schedules_per_user"] == 10
    assert info["supports_holiday_schedules"] is True
    assert info["max_holiday_schedules"] == 10


# --- PIN boundary validation tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_pin_too_long(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential rejects PIN exceeding max length."""
    with pytest.raises(ServiceValidationError, match="PIN length must be between"):
        await hass.services.async_call(
            DOMAIN,
            "set_lock_credential",
            {
                CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.CREDENTIAL_TYPE: "pin",
                MatterServiceArgument.CREDENTIAL_DATA: "123456789",  # 9 digits, max is 8
                MatterServiceArgument.CREDENTIAL_INDEX: 1,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_pin_exact_min_length(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential accepts PIN at exact minimum length."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {"credentialExists": False, "userIndex": None, "nextCredentialIndex": 2},
            {"status": 0, "userIndex": 1, "nextCredentialIndex": 2},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_DATA: "1234",  # Exactly 4 digits (min)
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"]["credential_index"] == 1


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_pin_exact_max_length(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential accepts PIN at exact maximum length."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {"credentialExists": False, "userIndex": None, "nextCredentialIndex": 2},
            {"status": 0, "userIndex": 1, "nextCredentialIndex": 2},
        ]
    )

    result = await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_DATA: "12345678",  # Exactly 8 digits (max)
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert result["lock.mock_door_lock"]["credential_index"] == 1


# --- set_lock_credential with user_status and user_type params ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/257/65532": _FEATURE_USR_PIN,
            "1/257/24": 4,  # MinPINCodeLength
            "1/257/23": 8,  # MaxPINCodeLength
        }
    ],
)
async def test_set_lock_credential_with_user_status_and_type(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_credential passes user_status and user_type to command."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {"credentialExists": False, "userIndex": None, "nextCredentialIndex": 2},
            {"status": 0, "userIndex": 1, "nextCredentialIndex": 2},
        ]
    )

    await hass.services.async_call(
        DOMAIN,
        "set_lock_credential",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.CREDENTIAL_TYPE: "pin",
            MatterServiceArgument.CREDENTIAL_DATA: "1234",
            MatterServiceArgument.CREDENTIAL_INDEX: 1,
            MatterServiceArgument.USER_STATUS: "occupied_disabled",
            MatterServiceArgument.USER_TYPE: "non_access_user",
        },
        blocking=True,
        return_response=True,
    )

    # Verify SetCredential was called with resolved user_status and user_type
    set_cred_call = matter_client.send_device_command.call_args_list[1]
    assert (
        set_cred_call.kwargs["command"].userStatus
        == clusters.DoorLock.Enums.UserStatusEnum.kOccupiedDisabled
    )
    assert (
        set_cred_call.kwargs["command"].userType
        == clusters.DoorLock.Enums.UserTypeEnum.kNonAccessUser
    )


# --- set_lock_user with explicit params tests ---


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_set_lock_user_new_with_explicit_params(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_user creates new user with explicit type and credential rule."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {"userStatus": None},  # GetUser(1): empty slot
            None,  # SetUser: success
        ]
    )

    await hass.services.async_call(
        DOMAIN,
        "set_lock_user",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.USER_NAME: "Restricted",
            MatterServiceArgument.USER_TYPE: "week_day_schedule_user",
            MatterServiceArgument.CREDENTIAL_RULE: "dual",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    set_user_cmd = matter_client.send_device_command.call_args_list[1]
    assert set_user_cmd == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetUser(
            operationType=clusters.DoorLock.Enums.DataOperationTypeEnum.kAdd,
            userIndex=1,
            userName="Restricted",
            userUniqueID=None,
            userStatus=clusters.DoorLock.Enums.UserStatusEnum.kOccupiedEnabled,
            userType=clusters.DoorLock.Enums.UserTypeEnum.kWeekDayScheduleUser,
            credentialRule=clusters.DoorLock.Enums.CredentialRuleEnum.kDual,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_PIN}])
async def test_set_lock_user_update_with_explicit_type_and_rule(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_lock_user updates existing user with explicit type and rule."""
    matter_client.send_device_command = AsyncMock(
        side_effect=[
            {  # GetUser: existing user
                "userStatus": 1,
                "userName": "Old Name",
                "userUniqueID": 42,
                "userType": 0,  # kUnrestrictedUser
                "credentialRule": 0,  # kSingle
                "credentials": None,
            },
            None,  # SetUser: modify
        ]
    )

    await hass.services.async_call(
        DOMAIN,
        "set_lock_user",
        {
            CommonServiceArgument.ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.USER_INDEX: 3,
            MatterServiceArgument.USER_TYPE: "programming_user",
            MatterServiceArgument.CREDENTIAL_RULE: "tri",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    set_user_cmd = matter_client.send_device_command.call_args_list[1]
    assert set_user_cmd == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetUser(
            operationType=clusters.DoorLock.Enums.DataOperationTypeEnum.kModify,
            userIndex=3,
            userName="Old Name",  # Preserved
            userUniqueID=42,  # Preserved
            userStatus=1,  # Preserved
            userType=clusters.DoorLock.Enums.UserTypeEnum.kProgrammingUser,
            credentialRule=clusters.DoorLock.Enums.CredentialRuleEnum.kTri,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_WDSCH}])
async def test_set_week_day_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_week_day_schedule entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "set_week_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.WEEK_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
            MatterServiceArgument.DAYS: ["monday", "wednesday"],
            MatterServiceArgument.START_TIME: "08:00:00",
            MatterServiceArgument.END_TIME: "17:30:00",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetWeekDaySchedule(
            weekDayIndex=1,
            userIndex=2,
            daysMask=2 | 8,  # kMonday | kWednesday
            startHour=8,
            startMinute=0,
            endHour=17,
            endMinute=30,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_WDSCH}])
async def test_set_week_day_schedule_rejects_seconds(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_week_day_schedule rejects a time with seconds.

    WeekDaySchedule only carries hour and minute; seconds would otherwise be
    silently dropped instead of configuring what the user asked for.
    """
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(ServiceValidationError, match="whole minute"):
        await hass.services.async_call(
            DOMAIN,
            "set_week_day_schedule",
            {
                ATTR_ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "08:00:30",
                MatterServiceArgument.END_TIME: "17:00:00",
            },
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        pytest.param(
            "set_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "08:00:00",
                MatterServiceArgument.END_TIME: "17:00:00",
            },
            id="wdsch",
        ),
        pytest.param(
            "set_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: datetime(2024, 1, 1, 8, 0, 0),
                MatterServiceArgument.END_DATE_TIME: datetime(2024, 1, 2, 8, 0, 0),
            },
            id="ydsch",
        ),
        pytest.param(
            "set_holiday_schedule",
            {
                MatterServiceArgument.HOLIDAY_INDEX: 1,
                MatterServiceArgument.START_DATE_TIME: datetime(2024, 1, 1, 8, 0, 0),
                MatterServiceArgument.END_DATE_TIME: datetime(2024, 1, 2, 8, 0, 0),
                MatterServiceArgument.OPERATING_MODE: "normal",
            },
            id="hdsch",
        ),
    ],
)
async def test_schedule_services_on_lock_without_feature_map_attribute(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test schedule services raise when the lock reports no FeatureMap at all.

    A lock always reports FeatureMap in practice (it's a mandatory global
    attribute), but the integration still guards against a missing/uncached
    value defensively; patch the read to exercise that branch.
    """
    with (
        patch(
            "homeassistant.components.matter.lock_helpers._get_feature_map",
            return_value=None,
        ),
        pytest.raises(ServiceValidationError, match="does not support"),
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_WDSCH}])
async def test_get_week_day_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_week_day_schedule entity service returns an existing schedule."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "weekDayIndex": 1,
            "userIndex": 2,
            "status": 0,  # kSuccess
            "daysMask": 2 | 8,  # kMonday | kWednesday
            "startHour": 8,
            "startMinute": 0,
            "endHour": 17,
            "endMinute": 30,
        }
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_week_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.WEEK_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
        },
        blocking=True,
        return_response=True,
    )

    assert result == {
        "lock.mock_door_lock": {
            "exists": True,
            "days": ["monday", "wednesday"],
            "start_time": "08:00",
            "end_time": "17:30",
        }
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_WDSCH}])
async def test_clear_week_day_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_week_day_schedule entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_week_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.WEEK_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearWeekDaySchedule(
            weekDayIndex=1,
            userIndex=2,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_WDSCH}])
async def test_clear_week_day_schedule_rejects_clear_all_users_sentinel(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_week_day_schedule rejects CLEAR_ALL_INDEX as a user_index.

    The spec defines CLEAR_ALL_INDEX as the "all users" sentinel for
    ClearUser/ClearCredential only, not for ClearWeekDaySchedule.
    """
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            DOMAIN,
            "clear_week_day_schedule",
            {
                ATTR_ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: CLEAR_ALL_INDEX,
            },
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_set_year_day_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_year_day_schedule entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "set_year_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.YEAR_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
            MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
            MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetYearDaySchedule(
            yearDayIndex=1,
            userIndex=2,
            localStartTime=757411200,
            localEndTime=770580000,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_set_year_day_schedule_timezone_aware_datetimes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_year_day_schedule normalizes timezone-aware datetimes.

    A rendered template such as `{{ now() + timedelta(days=1) }}` produces a
    timezone-aware datetime; it must be converted to local wall-clock time
    instead of raising on the naive Local{Start,End}Time arithmetic.
    """
    matter_client.send_device_command = AsyncMock(return_value=None)
    aware_start = datetime.fromisoformat("2024-01-01T09:00:00+01:00")
    aware_end = datetime.fromisoformat("2024-06-01T19:00:00+01:00")

    await hass.services.async_call(
        DOMAIN,
        "set_year_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.YEAR_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
            MatterServiceArgument.START_DATE_TIME: aware_start.isoformat(),
            MatterServiceArgument.END_DATE_TIME: aware_end.isoformat(),
        },
        blocking=True,
    )

    # Converted to naive local wall-clock time before being diffed from the
    # Matter epoch, the same as a naive input would be.
    local_epoch = datetime(2000, 1, 1)
    expected_start = int(
        (
            dt_util.as_local(aware_start).replace(tzinfo=None) - local_epoch
        ).total_seconds()
    )
    expected_end = int(
        (dt_util.as_local(aware_end).replace(tzinfo=None) - local_epoch).total_seconds()
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetYearDaySchedule(
            yearDayIndex=1,
            userIndex=2,
            localStartTime=expected_start,
            localEndTime=expected_end,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_set_year_day_schedule_mixed_aware_and_naive_datetimes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_year_day_schedule accepts one aware and one naive datetime."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "set_year_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.YEAR_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
            MatterServiceArgument.START_DATE_TIME: "2024-01-01 09:00:00+01:00",
            MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
@pytest.mark.parametrize(
    "start_date_time",
    [
        pytest.param("1999-12-31 23:59:59", id="before_epoch"),
        pytest.param("2136-02-07 06:28:16", id="after_uint32_max"),
    ],
)
async def test_set_year_day_schedule_date_out_of_range(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    start_date_time: str,
) -> None:
    """Test set_year_day_schedule rejects dates outside the uint32 range."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(ServiceValidationError, match="must be between"):
        await hass.services.async_call(
            DOMAIN,
            "set_year_day_schedule",
            {
                ATTR_ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: start_date_time,
                MatterServiceArgument.END_DATE_TIME: "2136-02-07 06:28:15",
            },
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_set_year_day_schedule_aware_date_overflow(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_year_day_schedule rejects an aware date that overflows on conversion."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(ServiceValidationError, match="must be between"):
        await hass.services.async_call(
            DOMAIN,
            "set_year_day_schedule",
            {
                ATTR_ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "9999-12-31T23:59:59-12:00",
            },
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_set_year_day_schedule_same_second(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_year_day_schedule rejects start and end within the same second."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    # Local{Start,End}Time only has whole seconds, so both encode to the same value.
    with pytest.raises(ServiceValidationError, match="end time must be after"):
        await hass.services.async_call(
            DOMAIN,
            "set_year_day_schedule",
            {
                ATTR_ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 00:00:00.1",
                MatterServiceArgument.END_DATE_TIME: "2024-01-01 00:00:00.9",
            },
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_get_year_day_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_year_day_schedule entity service returns an existing schedule."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "yearDayIndex": 1,
            "userIndex": 2,
            "status": 0,  # kSuccess
            "localStartTime": 757411200,
            "localEndTime": 770580000,
        }
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_year_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.YEAR_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
        },
        blocking=True,
        return_response=True,
    )

    assert result == {
        "lock.mock_door_lock": {
            "exists": True,
            "start_date_time": "2024-01-01T08:00:00",
            "end_date_time": "2024-06-01T18:00:00",
        }
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_clear_year_day_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_year_day_schedule entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_year_day_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.YEAR_DAY_INDEX: 1,
            MatterServiceArgument.USER_INDEX: 2,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearYearDaySchedule(
            yearDayIndex=1,
            userIndex=2,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_USR_YDSCH}])
async def test_clear_year_day_schedule_rejects_clear_all_users_sentinel(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_year_day_schedule rejects CLEAR_ALL_INDEX as a user_index.

    The spec defines CLEAR_ALL_INDEX as the "all users" sentinel for
    ClearUser/ClearCredential only, not for ClearYearDaySchedule.
    """
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            DOMAIN,
            "clear_year_day_schedule",
            {
                ATTR_ENTITY_ID: "lock.mock_door_lock",
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: CLEAR_ALL_INDEX,
            },
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_HDSCH}])
async def test_set_holiday_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_holiday_schedule entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "set_holiday_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.HOLIDAY_INDEX: 1,
            MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
            MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
            MatterServiceArgument.OPERATING_MODE: "vacation",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetHolidaySchedule(
            holidayIndex=1,
            localStartTime=757411200,
            localEndTime=770580000,
            operatingMode=clusters.DoorLock.Enums.OperatingModeEnum.kVacation,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_HDSCH}])
async def test_set_holiday_schedule_timezone_aware_datetimes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test set_holiday_schedule normalizes timezone-aware datetimes.

    A rendered template such as `{{ now() + timedelta(days=1) }}` produces a
    timezone-aware datetime; it must be converted to local wall-clock time
    instead of raising on the naive Local{Start,End}Time arithmetic.
    """
    matter_client.send_device_command = AsyncMock(return_value=None)
    aware_start = datetime.fromisoformat("2024-01-01T09:00:00+01:00")
    aware_end = datetime.fromisoformat("2024-06-01T19:00:00+01:00")

    await hass.services.async_call(
        DOMAIN,
        "set_holiday_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.HOLIDAY_INDEX: 1,
            MatterServiceArgument.START_DATE_TIME: aware_start.isoformat(),
            MatterServiceArgument.END_DATE_TIME: aware_end.isoformat(),
            MatterServiceArgument.OPERATING_MODE: "vacation",
        },
        blocking=True,
    )

    # Converted to naive local wall-clock time before being diffed from the
    # Matter epoch, the same as a naive input would be.
    local_epoch = datetime(2000, 1, 1)
    expected_start = int(
        (
            dt_util.as_local(aware_start).replace(tzinfo=None) - local_epoch
        ).total_seconds()
    )
    expected_end = int(
        (dt_util.as_local(aware_end).replace(tzinfo=None) - local_epoch).total_seconds()
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.SetHolidaySchedule(
            holidayIndex=1,
            localStartTime=expected_start,
            localEndTime=expected_end,
            operatingMode=clusters.DoorLock.Enums.OperatingModeEnum.kVacation,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_HDSCH}])
async def test_get_holiday_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_holiday_schedule entity service returns an existing schedule."""
    matter_client.send_device_command = AsyncMock(
        return_value={
            "holidayIndex": 1,
            "status": 0,  # kSuccess
            "localStartTime": 757411200,
            "localEndTime": 770580000,
            "operatingMode": 1,  # kVacation
        }
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_holiday_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.HOLIDAY_INDEX: 1,
        },
        blocking=True,
        return_response=True,
    )

    assert result == {
        "lock.mock_door_lock": {
            "exists": True,
            "start_date_time": "2024-01-01T08:00:00",
            "end_date_time": "2024-06-01T18:00:00",
            "operating_mode": "vacation",
        }
    }


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize("attributes", [{"1/257/65532": _FEATURE_HDSCH}])
async def test_clear_holiday_schedule_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test clear_holiday_schedule entity service."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "clear_holiday_schedule",
        {
            ATTR_ENTITY_ID: "lock.mock_door_lock",
            MatterServiceArgument.HOLIDAY_INDEX: 1,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.DoorLock.Commands.ClearHolidaySchedule(
            holidayIndex=1,
        ),
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("attributes", "service", "service_data"),
    [
        pytest.param(
            {"1/257/65532": _FEATURE_USR_WDSCH},
            "set_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "17:00:00",
                MatterServiceArgument.END_TIME: "08:00:00",
            },
            id="week_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR_YDSCH},
            "set_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-06-01 18:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-01-01 08:00:00",
            },
            id="year_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_HDSCH},
            "set_holiday_schedule",
            {
                MatterServiceArgument.HOLIDAY_INDEX: 1,
                MatterServiceArgument.START_DATE_TIME: "2024-06-01 18:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.OPERATING_MODE: "vacation",
            },
            id="holiday",
        ),
    ],
)
async def test_set_schedule_invalid_time(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test the set schedule actions raise when end time is not after start time."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(ServiceValidationError, match="end time must be after"):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("attributes", "service", "service_data"),
    [
        pytest.param(
            {"1/257/65532": _FEATURE_USR},
            "set_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "08:00:00",
                MatterServiceArgument.END_TIME: "17:00:00",
            },
            id="set_week_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR},
            "clear_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            id="clear_week_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR},
            "set_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
            },
            id="set_year_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR},
            "clear_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            id="clear_year_day",
        ),
        pytest.param(
            {"1/257/65532": 0},
            "set_holiday_schedule",
            {
                MatterServiceArgument.HOLIDAY_INDEX: 1,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
                MatterServiceArgument.OPERATING_MODE: "vacation",
            },
            id="set_holiday",
        ),
        pytest.param(
            {"1/257/65532": 0},
            "clear_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 1},
            id="clear_holiday",
        ),
    ],
)
async def test_schedule_services_on_lock_without_feature(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test the schedule actions raise on a lock without the matching feature."""
    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("attributes", "service", "service_data", "expected"),
    [
        pytest.param(
            {"1/257/65532": _FEATURE_USR_WDSCH},
            "get_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            {"exists": False, "days": [], "start_time": None, "end_time": None},
            id="week_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR_YDSCH},
            "get_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            {"exists": False, "start_date_time": None, "end_date_time": None},
            id="year_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_HDSCH},
            "get_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 1},
            {
                "exists": False,
                "start_date_time": None,
                "end_date_time": None,
                "operating_mode": None,
            },
            id="holiday",
        ),
    ],
)
async def test_get_schedule_not_found(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test the get schedule actions return exists=False for an empty slot."""
    matter_client.send_device_command = AsyncMock(
        return_value={"status": 139}  # kNotFound
    )

    result = await hass.services.async_call(
        DOMAIN,
        service,
        {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
        blocking=True,
        return_response=True,
    )

    assert result == {"lock.mock_door_lock": expected}


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("attributes", "service", "service_data"),
    [
        pytest.param(
            {"1/257/65532": _FEATURE_USR_WDSCH},
            "get_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            id="week_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR_YDSCH},
            "get_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            id="year_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_HDSCH},
            "get_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 1},
            id="holiday",
        ),
    ],
)
@pytest.mark.parametrize(
    ("status_code", "expected_match"),
    [
        pytest.param(1, "failure", id="kFailure"),
        pytest.param(133, "invalid_field", id="kInvalidField"),
    ],
)
async def test_get_schedule_status_failure(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
    status_code: int,
    expected_match: str,
) -> None:
    """Test the get schedule actions raise on a non-success, non-not-found status."""
    matter_client.send_device_command = AsyncMock(return_value={"status": status_code})

    with pytest.raises(HomeAssistantError, match=expected_match):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    ("attributes", "service", "service_data", "expected_command"),
    [
        pytest.param(
            {"1/257/65532": _FEATURE_USR_WDSCH},
            "clear_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 254,
                MatterServiceArgument.USER_INDEX: 300,
            },
            clusters.DoorLock.Commands.ClearWeekDaySchedule(
                weekDayIndex=254, userIndex=300
            ),
            id="week_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_USR_YDSCH},
            "clear_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 254,
                MatterServiceArgument.USER_INDEX: 300,
            },
            clusters.DoorLock.Commands.ClearYearDaySchedule(
                yearDayIndex=254, userIndex=300
            ),
            id="year_day",
        ),
        pytest.param(
            {"1/257/65532": _FEATURE_HDSCH},
            "clear_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 254},
            clusters.DoorLock.Commands.ClearHolidaySchedule(holidayIndex=254),
            id="holiday",
        ),
    ],
)
async def test_clear_schedule_all_indices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
    expected_command: Any,
) -> None:
    """Test the clear schedule actions with the clear-all-schedules sentinel index.

    user_index is a plain index here: unlike ClearUser/ClearCredential, the
    spec defines no "all users" sentinel for the schedule clear commands.
    """
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        service,
        {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
        blocking=True,
    )

    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=expected_command,
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock_with_schedules"])
@pytest.mark.parametrize(
    ("service", "service_data", "expected_command"),
    [
        pytest.param(
            "set_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "08:00:00",
                MatterServiceArgument.END_TIME: "17:30:00",
            },
            clusters.DoorLock.Commands.SetWeekDaySchedule(
                weekDayIndex=1,
                userIndex=2,
                daysMask=2,
                startHour=8,
                startMinute=0,
                endHour=17,
                endMinute=30,
            ),
            id="week_day",
        ),
        pytest.param(
            "set_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
            },
            clusters.DoorLock.Commands.SetYearDaySchedule(
                yearDayIndex=1,
                userIndex=2,
                localStartTime=757411200,
                localEndTime=770580000,
            ),
            id="year_day",
        ),
        pytest.param(
            "set_holiday_schedule",
            {
                MatterServiceArgument.HOLIDAY_INDEX: 1,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
                MatterServiceArgument.OPERATING_MODE: "vacation",
            },
            clusters.DoorLock.Commands.SetHolidaySchedule(
                holidayIndex=1,
                localStartTime=757411200,
                localEndTime=770580000,
                operatingMode=clusters.DoorLock.Enums.OperatingModeEnum.kVacation,
            ),
            id="holiday",
        ),
    ],
)
async def test_schedule_services_on_lock_with_schedules_fixture(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
    service_data: dict[str, Any],
    expected_command: Any,
) -> None:
    """Test the schedule actions on a lock whose fixture advertises all schedule features."""
    matter_client.send_device_command = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        service,
        {ATTR_ENTITY_ID: "lock.mock_door_lock_with_schedules", **service_data},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=expected_command,
        timed_request_timeout_ms=10000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
@pytest.mark.parametrize(
    "attributes",
    [{"1/257/65532": _FEATURE_USR_WDSCH | _FEATURE_YDSCH | _FEATURE_HDSCH}],
)
@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        pytest.param(
            "set_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.DAYS: ["monday"],
                MatterServiceArgument.START_TIME: "08:00:00",
                MatterServiceArgument.END_TIME: "17:30:00",
            },
            id="set_week_day_schedule",
        ),
        pytest.param(
            "clear_week_day_schedule",
            {
                MatterServiceArgument.WEEK_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            id="clear_week_day_schedule",
        ),
        pytest.param(
            "set_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
            },
            id="set_year_day_schedule",
        ),
        pytest.param(
            "clear_year_day_schedule",
            {
                MatterServiceArgument.YEAR_DAY_INDEX: 1,
                MatterServiceArgument.USER_INDEX: 2,
            },
            id="clear_year_day_schedule",
        ),
        pytest.param(
            "set_holiday_schedule",
            {
                MatterServiceArgument.HOLIDAY_INDEX: 1,
                MatterServiceArgument.START_DATE_TIME: "2024-01-01 08:00:00",
                MatterServiceArgument.END_DATE_TIME: "2024-06-01 18:00:00",
                MatterServiceArgument.OPERATING_MODE: "vacation",
            },
            id="set_holiday_schedule",
        ),
        pytest.param(
            "clear_holiday_schedule",
            {MatterServiceArgument.HOLIDAY_INDEX: 1},
            id="clear_holiday_schedule",
        ),
    ],
)
async def test_schedule_services_require_admin(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    hass_read_only_user: MockUser,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test schedule set and clear services require an admin user."""
    hass_read_only_user.mock_policy({"entities": {"all": {"control": True}}})
    matter_client.send_device_command = AsyncMock(return_value=None)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: "lock.mock_door_lock", **service_data},
            context=Context(user_id=hass_read_only_user.id),
            blocking=True,
        )

    matter_client.send_device_command.assert_not_called()
