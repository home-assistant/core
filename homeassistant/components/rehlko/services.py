"""Actions for the Rehlko integration."""

from enum import StrEnum
from typing import Any, Final, cast

from aiokem import AuthenticationError
import probatio

from homeassistant.const import CONF_EMAIL, CommonServiceArgument
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import selector, service

from .const import CONNECTION_EXCEPTIONS, DOMAIN
from .coordinator import RehlkoConfigEntry, RehlkoUpdateCoordinator

MESSAGE_ID = "id"
NOTIFICATION_DEVICE_ID = "deviceId"


class RehlkoService(StrEnum):
    """Rehlko actions."""

    GET_MESSAGES = "get_messages"


class RehlkoServiceArgument(StrEnum):
    """Rehlko action arguments."""

    MESSAGE_TYPE = "message_type"
    LAST_MESSAGE_ID = "last_message_id"
    LIMIT = "limit"


class RehlkoMessageType(StrEnum):
    """Types of messages a generator keeps."""

    ALERTS = "alerts"
    EVENTS = "events"
    NOTIFICATIONS = "notifications"


SERVICE_GET_MESSAGES_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.DEVICE_ID): selector.DeviceSelector(
            {"integration": DOMAIN}
        ),
        probatio.Required(RehlkoServiceArgument.MESSAGE_TYPE): probatio.Coerce(
            RehlkoMessageType
        ),
        probatio.Optional(RehlkoServiceArgument.LAST_MESSAGE_ID): probatio.Coerce(int),
        probatio.Optional(RehlkoServiceArgument.LIMIT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        ),
    }
)


def _get_coordinator(hass: HomeAssistant, device_id: str) -> RehlkoUpdateCoordinator:
    """Get the coordinator of the generator behind a device."""
    config_entry: RehlkoConfigEntry
    device, config_entry = service.async_get_device_and_config_entry(
        hass, DOMAIN, device_id
    )
    for generator_id, coordinator in config_entry.runtime_data.coordinators.items():
        if (DOMAIN, f"{config_entry.unique_id}_{generator_id}") in device.identifiers:
            return coordinator
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="device_not_found",
    )


async def _async_fetch_messages(
    coordinator: RehlkoUpdateCoordinator, message_type: RehlkoMessageType
) -> list[dict[str, Any]]:
    """Fetch the messages of a type for a generator, newest first."""
    rehlko = coordinator.rehlko
    generator_id = coordinator.device_id
    if message_type is RehlkoMessageType.ALERTS:
        return await rehlko.get_alerts(generator_id)
    if message_type is RehlkoMessageType.EVENTS:
        return await rehlko.get_events(generator_id)
    # Notifications are per account
    return [
        notification
        for notification in await rehlko.get_notifications()
        if notification.get(NOTIFICATION_DEVICE_ID) == generator_id
    ]


async def _async_get_messages(call: ServiceCall) -> ServiceResponse:
    """Return the messages of a generator."""
    coordinator = _get_coordinator(
        call.hass, call.data[CommonServiceArgument.DEVICE_ID]
    )
    try:
        messages = await _async_fetch_messages(
            coordinator, call.data[RehlkoServiceArgument.MESSAGE_TYPE]
        )
    except AuthenticationError as err:
        coordinator.config_entry.async_start_reauth(call.hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
            translation_placeholders={
                "email": coordinator.config_entry.data[CONF_EMAIL]
            },
        ) from err
    except CONNECTION_EXCEPTIONS as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err
    # IDs are not ordered, so the newer messages are the ones listed before it
    if (last_id := call.data.get(RehlkoServiceArgument.LAST_MESSAGE_ID)) is not None:
        for index, message in enumerate(messages):
            if message.get(MESSAGE_ID) == last_id:
                messages = messages[:index]
                break
    if (limit := call.data.get(RehlkoServiceArgument.LIMIT)) is not None:
        messages = messages[:limit]
    return cast(ServiceResponse, {"messages": messages})


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the Rehlko actions."""
    hass.services.async_register(
        DOMAIN,
        RehlkoService.GET_MESSAGES,
        _async_get_messages,
        schema=SERVICE_GET_MESSAGES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
