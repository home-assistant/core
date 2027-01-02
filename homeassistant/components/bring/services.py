"""Actions for Bring! integration."""

from enum import StrEnum

from bring_api import (
    ActivityType,
    BringAuthException,
    BringNotificationType,
    BringRequestException,
    ReactionType,
)
import probatio

from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    service,
)

from .const import DOMAIN
from .coordinator import BringConfigEntry

ATTR_ACTIVITY = "uuid"
ATTR_RECEIVER = "publicUserUuid"


class BringService(StrEnum):
    """Store keys for Bring! services."""

    SEND_MESSAGE = "send_message"
    SEND_REACTION = "send_reaction"


class BringServiceArgument(StrEnum):
    """Store keys for Bring! service arguments."""

    MESSAGE = "message"
    ITEM = "item"
    REACTION = "reaction"


SERVICE_ACTIVITY_STREAM_REACTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.ENTITY_ID): cv.entity_id,
        probatio.Required(BringServiceArgument.REACTION): probatio.All(
            probatio.Upper,
            probatio.Coerce(ReactionType),
        ),
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up services for Bring! integration."""

    async def async_send_activity_stream_reaction(call: ServiceCall) -> None:
        """Send a reaction in response to recent activity of a list member."""

        if (
            not (state := hass.states.get(call.data[CommonServiceArgument.ENTITY_ID]))
            or not (
                entity := er.async_get(hass).async_get(
                    call.data[CommonServiceArgument.ENTITY_ID]
                )
            )
            or not entity.config_entry_id
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={
                    "entity_id": call.data[CommonServiceArgument.ENTITY_ID],
                },
            )
        config_entry: BringConfigEntry = service.async_get_config_entry(
            hass, DOMAIN, entity.config_entry_id
        )

        coordinator = config_entry.runtime_data.data

        list_uuid = entity.unique_id.split("_")[1]

        activity = state.attributes[EventEntityStateAttribute.EVENT_TYPE]

        reaction: ReactionType = call.data[BringServiceArgument.REACTION]

        if not activity:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="activity_not_found",
            )
        try:
            await coordinator.bring.notify(
                list_uuid,
                BringNotificationType.LIST_ACTIVITY_STREAM_REACTION,
                receiver=state.attributes[ATTR_RECEIVER],
                activity=state.attributes[ATTR_ACTIVITY],
                activity_type=ActivityType(activity.upper()),
                reaction=reaction,
            )
        except (BringRequestException, BringAuthException) as e:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="reaction_request_failed",
            ) from e

    hass.services.async_register(
        DOMAIN,
        BringService.SEND_REACTION,
        async_send_activity_stream_reaction,
        SERVICE_ACTIVITY_STREAM_REACTION_SCHEMA,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        BringService.SEND_MESSAGE,
        entity_domain=TODO_DOMAIN,
        schema={
            probatio.Required(BringServiceArgument.MESSAGE): probatio.All(
                probatio.Upper, probatio.Coerce(BringNotificationType)
            ),
            probatio.Optional(BringServiceArgument.ITEM): cv.string,
        },
        func="async_send_message",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "set_item_label",
        entity_domain=TODO_DOMAIN,
        schema={
            probatio.Required("item"): cv.string,
            probatio.Required("label"): probatio.In(
                ("urgent", "convenient", "discounted")
            ),
            probatio.Required("enabled"): cv.boolean,
        },
        func="async_set_item_label",
    )
