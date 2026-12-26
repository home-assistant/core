"""Test Matter notify entities."""

from unittest.mock import ANY, MagicMock, call

from chip.clusters import Objects as clusters
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.models.node import MatterNode
from matter_server.common.errors import MatterError
import pytest
from syrupy.assertion import SnapshotAssertion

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
async def test_present_message(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test presenting a message."""
    freezer.move_to("2026-12-26T12:00:00+00:00")
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.SEND_MESSAGE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            NotifyServiceArgument.MESSAGE: "Water leak",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.Messages.Commands.PresentMessagesRequest(
                messageID=ANY,
                priority=clusters.Messages.Enums.MessagePriorityEnum.kMedium,
                duration=60000,
                messageText="Water leak",
            ),
        )
    ]
    command = matter_client.send_device_command.call_args.kwargs["command"]
    assert len(command.messageID) == 16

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
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                NotifyServiceArgument.MESSAGE: "Water leak",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNKNOWN
