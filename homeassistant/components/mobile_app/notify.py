"""Support for mobile_app push notifications."""
# pylint: disable=home-assistant-use-runtime-data  # Uses legacy hass.data[DOMAIN] pattern

import asyncio
from collections.abc import Mapping
from functools import partial
from http import HTTPStatus
import logging
from typing import Any, override

from aiohttp import ClientError, ClientSession

from homeassistant.components.notify import (
    ATTR_TITLE_DEFAULT,
    BaseNotificationService,
    NotifyEntity,
    NotifyEntityFeature,
    NotifyServiceArgument,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_APP_DATA,
    ATTR_APP_ID,
    ATTR_APP_VERSION,
    ATTR_DEVICE_ID,
    ATTR_DEVICE_NAME,
    ATTR_MANUFACTURER,
    ATTR_OS_VERSION,
    ATTR_PAYLOAD_DATA,
    ATTR_PAYLOAD_MESSAGE,
    ATTR_PAYLOAD_TITLE,
    ATTR_PUSH_RATE_LIMITS,
    ATTR_PUSH_RATE_LIMITS_ERRORS,
    ATTR_PUSH_RATE_LIMITS_MAXIMUM,
    ATTR_PUSH_RATE_LIMITS_RESETS_AT,
    ATTR_PUSH_RATE_LIMITS_SUCCESSFUL,
    ATTR_PUSH_TOKEN,
    ATTR_PUSH_URL,
    ATTR_WEBHOOK_ID,
    DATA_CONFIG_ENTRIES,
    DATA_NOTIFY,
    DATA_PUSH_CHANNEL,
    DOMAIN,
    MANUFACTURER_APPLE,
    SIGNAL_RECORD_NOTIFICATION,
)
from .helpers import device_info
from .live_activity import prepare_live_activity_remote_push
from .push_notification import PushChannel
from .util import supports_push

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Mobile app notify platform."""
    if supports_push(hass, entry.data[ATTR_WEBHOOK_ID]):
        async_add_entities(
            [MobileAppNotifyEntity(entry, async_get_clientsession(hass))]
        )


class MobileAppNotifyEntity(NotifyEntity):
    """Representation of a Mobile app notify entity."""

    _attr_has_entity_name = True
    _attr_translation_key = "notify"
    _attr_name = None
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, entry: ConfigEntry, session: ClientSession) -> None:
        """Initialize the notify entity."""

        self._attr_unique_id = entry.data[ATTR_DEVICE_ID]
        self._attr_device_info = device_info(entry.data)
        self._config_entry = entry
        self._session = session

    @override
    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a message via notify.send_message action."""

        data: dict[str, Any] = {}
        data[ATTR_PAYLOAD_MESSAGE] = message
        if title is not None:
            data[ATTR_PAYLOAD_TITLE] = title

        # The app may register again before a queued notification is sent
        device_name = self._config_entry.title
        registration = self._config_entry.data

        # Sends notification via local push if available
        # and fallback to cloud push if fails
        if (webhook_id := registration[ATTR_WEBHOOK_ID]) in self.hass.data[DOMAIN][
            DATA_PUSH_CHANNEL
        ]:
            push_channel: PushChannel = self.hass.data[DOMAIN][DATA_PUSH_CHANNEL][
                webhook_id
            ]
            push_channel.async_send_notification(
                data,
                partial(_send_message, self._session, device_name, registration),
            )
        # Sends notification via cloud push notification service
        elif ATTR_PUSH_URL in registration[ATTR_APP_DATA]:
            await _send_message(self._session, device_name, registration, data)
        else:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_not_connected_for_local_push_notifications",
                translation_placeholders={"device_name": device_name},
            )

    @callback
    def _async_handle_notification(self, webhook_id: str) -> None:
        """Handle notifications triggered externally."""
        if webhook_id == self._config_entry.data[ATTR_WEBHOOK_ID]:
            self._async_record_notification()

    @override
    async def async_added_to_hass(self) -> None:
        """Register callback."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_RECORD_NOTIFICATION, self._async_handle_notification
            )
        )


def push_registrations(hass: HomeAssistant) -> dict[str, str]:
    """Return a dictionary of push enabled registrations."""
    targets = {}

    for webhook_id, entry in hass.data[DOMAIN][DATA_CONFIG_ENTRIES].items():
        if not supports_push(hass, webhook_id):
            continue

        targets[entry.data[ATTR_DEVICE_NAME]] = webhook_id

    return targets


def log_rate_limits(device_name, resp, level=logging.INFO):
    """Output rate limit log line at given level."""
    if ATTR_PUSH_RATE_LIMITS not in resp:
        return

    rate_limits = resp[ATTR_PUSH_RATE_LIMITS]
    resets_at = rate_limits[ATTR_PUSH_RATE_LIMITS_RESETS_AT]
    resets_at_time = dt_util.parse_datetime(resets_at) - dt_util.utcnow()
    rate_limit_msg = (
        "mobile_app push notification rate limits for %s: "
        "%d sent, %d allowed, %d errors, "
        "resets in %s"
    )
    _LOGGER.log(
        level,
        rate_limit_msg,
        device_name,
        rate_limits[ATTR_PUSH_RATE_LIMITS_SUCCESSFUL],
        rate_limits[ATTR_PUSH_RATE_LIMITS_MAXIMUM],
        rate_limits[ATTR_PUSH_RATE_LIMITS_ERRORS],
        str(resets_at_time).split(".", maxsplit=1)[0],
    )


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> MobileAppNotificationService:
    """Get the mobile_app notification service."""
    service = hass.data[DOMAIN][DATA_NOTIFY] = MobileAppNotificationService()
    return service


class MobileAppNotificationService(BaseNotificationService):
    """Implement the notification service for mobile_app."""

    @property
    @override
    def targets(self) -> dict[str, str]:
        """Return a dictionary of registered targets."""
        return push_registrations(self.hass)

    @override
    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send a message to the Lambda APNS gateway."""
        data = {ATTR_PAYLOAD_MESSAGE: message}

        # Remove default title from notifications.
        if (
            title_arg := kwargs.get(NotifyServiceArgument.TITLE)
        ) is not None and title_arg != ATTR_TITLE_DEFAULT:
            data[ATTR_PAYLOAD_TITLE] = title_arg
        if not (targets := kwargs.get(NotifyServiceArgument.TARGET)):
            targets = push_registrations(self.hass).values()

        if (data_arg := kwargs.get(NotifyServiceArgument.DATA)) is not None:
            data[ATTR_PAYLOAD_DATA] = data_arg

        local_push_channels: dict[str, PushChannel] = self.hass.data[DOMAIN][
            DATA_PUSH_CHANNEL
        ]

        failed_targets = []
        for target in targets:
            entry: ConfigEntry = self.hass.data[DOMAIN][DATA_CONFIG_ENTRIES][target]

            if entry.data[ATTR_WEBHOOK_ID] != target:
                # The app is registering again with another webhook
                failed_targets.append(target)
                continue

            if target in local_push_channels:
                # The app may register again before a queued notification is sent
                local_push_channels[target].async_send_notification(
                    data,
                    partial(
                        self._async_send_remote_message_target, entry.title, entry.data
                    ),
                )
                async_dispatcher_send(self.hass, SIGNAL_RECORD_NOTIFICATION, target)
                continue

            # Test if local push only.
            if ATTR_PUSH_URL not in entry.data[ATTR_APP_DATA]:
                failed_targets.append(target)
                continue

            await self._async_send_remote_message_target(entry.title, entry.data, data)
            async_dispatcher_send(self.hass, SIGNAL_RECORD_NOTIFICATION, target)

        if failed_targets:
            raise HomeAssistantError(
                "Device(s) with webhook id(s)"
                f" {', '.join(failed_targets)}"
                " not connected to local push notifications"
            )

    async def _async_send_remote_message_target(
        self, device_name: str, registration: Mapping[str, Any], data: dict[str, Any]
    ) -> None:
        """Send a message to a target."""
        on_success_callback: CALLBACK_TYPE | None = None
        if registration[ATTR_MANUFACTURER] == MANUFACTURER_APPLE:
            data, on_success_callback = prepare_live_activity_remote_push(
                self.hass, registration, data
            )
        try:
            sent = await _send_message(
                async_get_clientsession(self.hass), device_name, registration, data
            )
        except HomeAssistantError as e:
            if e.translation_key == "rate_limit_exceeded_sending_notification":
                _LOGGER.warning(str(e))
            else:
                _LOGGER.error(str(e))
        else:
            if sent and on_success_callback:
                on_success_callback()


async def _send_message(
    session: ClientSession,
    device_name: str,
    registration: Mapping[str, Any],
    data: dict[str, Any],
) -> bool:
    """Send a message via cloud push notification services.

    Return True when the message was sent, False when the registration
    has no cloud push path.
    """
    if ATTR_PUSH_URL not in registration[ATTR_APP_DATA]:
        # Only the fallback of a notification whose local delivery was not
        # confirmed in time can reach this point without a push URL
        _LOGGER.warning(
            "Unable to send notification to %s via cloud push: no push URL registered",
            device_name,
        )
        return False

    reg_info = {
        ATTR_APP_ID: registration[ATTR_APP_ID],
        ATTR_APP_VERSION: registration[ATTR_APP_VERSION],
        ATTR_WEBHOOK_ID: registration[ATTR_WEBHOOK_ID],
    }
    if ATTR_OS_VERSION in registration:
        reg_info[ATTR_OS_VERSION] = registration[ATTR_OS_VERSION]

    try:
        async with asyncio.timeout(10):
            response = await session.post(
                registration[ATTR_APP_DATA][ATTR_PUSH_URL],
                json={
                    **data,
                    ATTR_PUSH_TOKEN: registration[ATTR_APP_DATA][ATTR_PUSH_TOKEN],
                    "registration_info": reg_info,
                },
            )
            result: dict[str, Any] = await response.json()

        log_rate_limits(device_name, result, logging.DEBUG)

        if response.status in (
            HTTPStatus.OK,
            HTTPStatus.CREATED,
            HTTPStatus.ACCEPTED,
        ):
            return True

        fallback_error = result.get("errorMessage", "Unknown error")
        fallback_message = (
            f"Internal server error, please try again later: {fallback_error}"
        )
        message = result.get("message", fallback_message)

        if "message" in result:
            if message[-1] not in [".", "?", "!"]:
                message += "."
            message += " This message is generated externally to Home Assistant."
        _LOGGER.debug("Error sending notification to %s: %s", device_name, message)

        if response.status == HTTPStatus.TOO_MANY_REQUESTS:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="rate_limit_exceeded_sending_notification",
                translation_placeholders={"device_name": device_name},
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="error_sending_notification",
            translation_placeholders={"device_name": device_name},
        )
    except TimeoutError as e:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="timeout_sending_notification",
            translation_placeholders={"device_name": device_name},
        ) from e
    except ClientError as e:
        _LOGGER.debug(
            "Error sending notification to %s [%s]:",
            device_name,
            registration[ATTR_APP_DATA][ATTR_PUSH_URL],
            exc_info=True,
        )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="error_sending_notification",
            translation_placeholders={"device_name": device_name},
        ) from e
