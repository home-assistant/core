"""Test Matter notify entities."""

import base64
from itertools import islice
from typing import Any
from unittest.mock import ANY, MagicMock, call
from uuid import UUID

from chip.clusters import Objects as clusters
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.models.node import MatterNode
from matter_server.common.errors import MatterError
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.matter import DOMAIN
from homeassistant.components.matter.const import MatterService, MatterServiceArgument
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import snapshot_matter_entities

ENTITY_ID = "notify.mock_tv_messages"
PRIORITY = clusters.Messages.Enums.MessagePriorityEnum


def _message(message_id: bytes) -> dict[str, Any]:
    """Return a message as reported by a device which leaves out the fabric index."""
    return {
        "0": base64.b64encode(message_id).decode(),
        "1": 1,
        "2": 0,
        "3": None,
        "4": 60000,
        "5": "Water leak",
    }


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.NOTIFY


@pytest.mark.usefixtures("matter_devices")
async def test_notify_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test notify entities."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.NOTIFY)


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.parametrize(
    "attributes",
    [{"1/151/65529": [clusters.Messages.Commands.CancelMessagesRequest.command_id]}],
)
@pytest.mark.usefixtures("matter_node")
async def test_no_entity_without_present_command(hass: HomeAssistant) -> None:
    """Test no entity is created if the device cannot present messages."""
    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.parametrize(
    ("domain", "service", "service_data", "priority", "duration"),
    [
        pytest.param(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {},
            PRIORITY.kMedium,
            60000,
            id="send_message",
        ),
        pytest.param(
            DOMAIN,
            MatterService.PRESENT_MESSAGE,
            {},
            PRIORITY.kMedium,
            60000,
            id="present_message_defaults",
        ),
        pytest.param(
            DOMAIN,
            MatterService.PRESENT_MESSAGE,
            {
                MatterServiceArgument.PRIORITY: "critical",
                MatterServiceArgument.DURATION: 5,
            },
            PRIORITY.kCritical,
            5000,
            id="present_message",
        ),
    ],
)
async def test_present_message(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
    domain: str,
    service: str,
    service_data: dict[str, Any],
    priority: clusters.Messages.Enums.MessagePriorityEnum,
    duration: int,
) -> None:
    """Test presenting a message."""
    freezer.move_to("2026-12-26T12:00:00+00:00")
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        domain,
        service,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            NotifyServiceArgument.MESSAGE: "Water leak",
            **service_data,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.Messages.Commands.PresentMessagesRequest(
                messageID=ANY,
                priority=priority,
                duration=duration,
                messageText="Water leak",
            ),
        )
    ]
    command = matter_client.send_device_command.call_args.kwargs["command"]
    assert UUID(bytes=command.messageID).version == 4

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "2026-12-26T12:00:00+00:00"


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.usefixtures("matter_node")
async def test_message_length_limit(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Test the message length is limited in bytes instead of characters."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.SEND_MESSAGE,
        {TargetKey.ENTITY_ID: ENTITY_ID, NotifyServiceArgument.MESSAGE: "é" * 128},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: ENTITY_ID, NotifyServiceArgument.MESSAGE: "é" * 129},
            blocking=True,
        )
    assert exc_info.value.translation_key == "message_too_long"
    assert matter_client.send_device_command.call_count == 1


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.usefixtures("matter_node")
async def test_present_message_error(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Test a failed message is not recorded as sent."""
    matter_client.send_device_command.side_effect = MatterError("Boom")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            MatterService.PRESENT_MESSAGE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MatterServiceArgument.MESSAGE: "Water leak",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.parametrize(
    "other_messages",
    [
        pytest.param([], id="only_own_messages"),
        pytest.param([{"254": 1}], id="other_fabric_without_id"),
        pytest.param(
            [_message(bytes(range(16))) | {"254": 1}], id="other_fabric_with_id"
        ),
        pytest.param([_message(bytes(range(16)))], id="unknown_fabric_with_id"),
    ],
)
@pytest.mark.parametrize(
    "batch_sizes",
    [pytest.param([2], id="one_request"), pytest.param([8, 1], id="two_requests")],
)
async def test_cancel_messages(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    other_messages: list[dict[str, Any]],
    batch_sizes: list[int],
) -> None:
    """Test only messages from Home Assistant are canceled, also after a reload."""
    for _ in range(sum(batch_sizes)):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                NotifyServiceArgument.MESSAGE: "Water leak",
            },
            blocking=True,
        )
    message_ids = [
        sent.kwargs["command"].messageID
        for sent in matter_client.send_device_command.call_args_list
    ]
    assert len(set(message_ids)) == sum(batch_sizes)

    # Messages sent before a restart must still be recognized
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    matter_client.send_device_command.reset_mock()

    async def refresh_attribute(node_id: int, attribute_path: str) -> None:
        """Store the messages which are on the device."""
        matter_node.update_attribute(
            attribute_path,
            [*other_messages, *(_message(message_id) for message_id in message_ids)],
        )

    matter_client.refresh_attribute.side_effect = refresh_attribute

    await hass.services.async_call(
        DOMAIN,
        MatterService.CANCEL_MESSAGES,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    matter_client.refresh_attribute.assert_awaited_once_with(
        matter_node.node_id, "1/151/0"
    )
    remaining_ids = iter(message_ids)
    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.Messages.Commands.CancelMessagesRequest(
                messageIDs=list(islice(remaining_ids, batch_size))
            ),
        )
        for batch_size in batch_sizes
    ]


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.parametrize("attributes", [{"1/151/0": [_message(bytes(range(16)))]}])
@pytest.mark.usefixtures("matter_node")
async def test_cancel_messages_only_other_messages(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Test no command is sent if all messages are from other controllers."""
    await hass.services.async_call(
        DOMAIN,
        MatterService.CANCEL_MESSAGES,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 0


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.usefixtures("matter_node")
async def test_cancel_messages_without_messages(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Test cancelling does not send a command when there are no messages."""
    await hass.services.async_call(
        DOMAIN,
        MatterService.CANCEL_MESSAGES,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 0


@pytest.mark.parametrize("node_fixture", ["mock_tv"])
@pytest.mark.usefixtures("matter_node")
async def test_cancel_messages_error(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Test cancelling fails if the messages cannot be read from the device."""
    matter_client.refresh_attribute.side_effect = MatterError("Boom")

    with pytest.raises(HomeAssistantError, match="Boom"):
        await hass.services.async_call(
            DOMAIN,
            MatterService.CANCEL_MESSAGES,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert matter_client.send_device_command.call_count == 0
