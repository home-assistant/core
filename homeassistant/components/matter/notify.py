"""Matter notify platform."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import batched
from typing import Any, cast, override
from uuid import uuid4

from chip.clusters import Objects as clusters

from homeassistant.components.notify import NotifyEntity, NotifyEntityDescription
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DEFAULT_MESSAGE_DURATION,
    DEFAULT_MESSAGE_PRIORITY,
    DOMAIN,
    MESSAGE_PRIORITY_MAP,
)
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema

# The Matter specification limits the UTF-8 encoded text, not the characters
MAX_MESSAGE_BYTES = 256

# Message IDs must be valid UUIDs, whose version and variant follow the first 6 bytes
MESSAGE_ID_PREFIX_BYTES = 6

# The Matter specification limits the number of message IDs in a cancel request
MAX_CANCEL_MESSAGE_IDS = 8


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter notify platform from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.NOTIFY, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterNotifyEntityDescription(NotifyEntityDescription, MatterEntityDescription):
    """Describe Matter notify entities."""


class MatterNotify(MatterEntity, NotifyEntity):
    """Representation of a Matter Messages cluster as notify entity."""

    entity_description: MatterNotifyEntityDescription

    @property
    def _message_id_prefix(self) -> bytes:
        """Return the start of the ID of all messages sent by this config entry."""
        entry = cast(MatterConfigEntry, self.platform.config_entry)
        return sha256(entry.entry_id.encode()).digest()[:MESSAGE_ID_PREFIX_BYTES]

    @override
    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Present a message with the default priority and duration."""
        await self._present_message(
            message, DEFAULT_MESSAGE_PRIORITY, DEFAULT_MESSAGE_DURATION
        )

    async def async_present_message(
        self, message: str, priority: str, duration: int
    ) -> None:
        """Present a message with the given priority and duration."""
        await self._present_message(message, priority, duration)
        self._async_record_notification()

    async def _present_message(
        self, message: str, priority: str, duration: int
    ) -> None:
        """Send a message to the device."""
        if len(message.encode()) > MAX_MESSAGE_BYTES:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="message_too_long",
                translation_placeholders={"max_bytes": str(MAX_MESSAGE_BYTES)},
            )
        await self.send_device_command(
            clusters.Messages.Commands.PresentMessagesRequest(
                messageID=self._message_id_prefix
                + uuid4().bytes[MESSAGE_ID_PREFIX_BYTES:],
                priority=MESSAGE_PRIORITY_MAP[priority],
                duration=duration * 1000,
                messageText=message,
            )
        )

    async def async_cancel_messages(self) -> None:
        """Cancel all messages from Home Assistant which are queued or showing."""
        # The subscription may not have reported a message that was just sent
        await self.refresh_attribute(clusters.Messages.Attributes.Messages)
        messages: list[clusters.Messages.Structs.MessageStruct] = (
            self.get_matter_attribute_value(clusters.Messages.Attributes.Messages) or []
        )
        # Devices may report the message IDs of other fabrics without a fabric index
        prefix = self._message_id_prefix
        message_ids = [
            message.messageID
            for message in messages
            if message.messageID.startswith(prefix)
        ]
        for batch in batched(message_ids, MAX_CANCEL_MESSAGE_IDS, strict=False):
            await self.send_device_command(
                clusters.Messages.Commands.CancelMessagesRequest(messageIDs=list(batch))
            )


# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.NOTIFY,
        entity_description=MatterNotifyEntityDescription(
            key="Messages",
            translation_key="messages",
        ),
        entity_class=MatterNotify,
        required_attributes=(clusters.Messages.Attributes.AcceptedCommandList,),
        value_contains=clusters.Messages.Commands.PresentMessagesRequest.command_id,
    ),
]
