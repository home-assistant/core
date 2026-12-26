"""Matter notify platform."""

from dataclasses import dataclass
from typing import Any, override
from uuid import uuid4

from chip.clusters import Objects as clusters

from homeassistant.components.notify import NotifyEntity, NotifyEntityDescription
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema

DEFAULT_MESSAGE_DURATION = 60  # seconds
# The Matter specification limits the UTF-8 encoded text, not the characters
MAX_MESSAGE_BYTES = 256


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

    @override
    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Present a message with the default priority and duration."""
        if len(message.encode()) > MAX_MESSAGE_BYTES:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="message_too_long",
                translation_placeholders={"max_bytes": str(MAX_MESSAGE_BYTES)},
            )
        await self.send_device_command(
            clusters.Messages.Commands.PresentMessagesRequest(
                messageID=uuid4().bytes,
                priority=clusters.Messages.Enums.MessagePriorityEnum.kMedium,
                duration=DEFAULT_MESSAGE_DURATION * 1000,
                messageText=message,
            )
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
