"""Mobile app websocket API."""
# pylint: disable=home-assistant-use-runtime-data  # Uses legacy hass.data[DOMAIN] pattern

from functools import wraps
from typing import Any

import probatio

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CONF_USER_ID,
    DATA_CONFIG_ENTRIES,
    DATA_NATIVE_AUDIO,
    DATA_PUSH_CHANNEL,
    DOMAIN,
)
from .native_audio import STATE_SCHEMA, NativeAudioChannel
from .push_notification import PushChannel


@callback
def async_setup_commands(hass):
    """Set up the mobile app websocket API."""
    websocket_api.async_register_command(hass, handle_push_notification_channel)
    websocket_api.async_register_command(hass, handle_push_notification_confirm)
    websocket_api.async_register_command(hass, handle_native_audio_channel)
    websocket_api.async_register_command(hass, handle_native_audio_state)
    websocket_api.async_register_command(hass, handle_native_audio_result)


def _ensure_webhook_access(func):
    """Decorate WS function to ensure user owns the webhook ID."""

    @callback
    @wraps(func)
    def with_webhook_access(hass, connection, msg):
        # Validate that the webhook ID is registered to
        # the user of the websocket connection
        config_entry = hass.data[DOMAIN][DATA_CONFIG_ENTRIES].get(msg["webhook_id"])

        if config_entry is None:
            connection.send_error(
                msg["id"], websocket_api.ERR_NOT_FOUND, "Webhook ID not found"
            )
            return

        if config_entry.data[CONF_USER_ID] != connection.user.id:
            connection.send_error(
                msg["id"],
                websocket_api.ERR_UNAUTHORIZED,
                "User not linked to this webhook ID",
            )
            return

        func(hass, connection, msg)

    return with_webhook_access


@callback
@_ensure_webhook_access
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "mobile_app/push_notification_confirm",
        probatio.Required("webhook_id"): str,
        probatio.Required("confirm_id"): str,
    }
)
def handle_push_notification_confirm(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Confirm receipt of a push notification."""
    channel: PushChannel | None = hass.data[DOMAIN][DATA_PUSH_CHANNEL].get(
        msg["webhook_id"]
    )
    if channel is None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "Push notification channel not found",
        )
        return

    if channel.async_confirm_notification(msg["confirm_id"]):
        connection.send_result(msg["id"])
    else:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "Push notification channel not found",
        )


@callback
@_ensure_webhook_access
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "mobile_app/native_audio_channel",
        probatio.Required("webhook_id"): str,
        probatio.Required("version"): probatio.In((1, 2)),
        probatio.Required("session_id"): probatio.All(str, probatio.Length(min=1)),
    }
)
def handle_native_audio_channel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Subscribe a registration's explicitly authorized native playback session."""
    channel: NativeAudioChannel = hass.data[DOMAIN][DATA_NATIVE_AUDIO][
        msg["webhook_id"]
    ]
    channel_id = channel.connect(
        connection,
        msg["id"],
        msg["session_id"],
        supports_server_paths=msg["version"] >= 2,
    )

    @callback
    def disconnect() -> None:
        if channel.owns(connection, channel_id):
            channel.disconnect(remove_subscription=False)

    connection.subscriptions[msg["id"]] = disconnect
    connection.send_result(msg["id"])
    connection.send_message(
        websocket_api.messages.event_message(
            msg["id"], {"type": "ready", "channel_id": channel_id}
        )
    )


def _native_audio_channel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> NativeAudioChannel | None:
    channel: NativeAudioChannel = hass.data[DOMAIN][DATA_NATIVE_AUDIO][
        msg["webhook_id"]
    ]
    if not channel.owns(connection, msg["channel_id"]):
        connection.send_error(
            msg["id"], "invalid_channel", "Native audio channel is no longer active"
        )
        return None
    return channel


@callback
@_ensure_webhook_access
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "mobile_app/native_audio_state",
        probatio.Required("webhook_id"): str,
        probatio.Required("channel_id"): str,
        probatio.Required("state"): STATE_SCHEMA,
    }
)
def handle_native_audio_state(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Report native state, never resource URLs or authentication context."""
    if (channel := _native_audio_channel(hass, connection, msg)) is None:
        return
    try:
        channel.update(msg["state"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_state", str(err))
        return
    connection.send_result(msg["id"])


@callback
@_ensure_webhook_access
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "mobile_app/native_audio_result",
        probatio.Required("webhook_id"): str,
        probatio.Required("channel_id"): str,
        probatio.Required("command_id"): str,
        probatio.Required("success"): bool,
        probatio.Optional("error"): str,
        probatio.Required("state"): STATE_SCHEMA,
    }
)
def handle_native_audio_result(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Acknowledge execution, not just receipt of a server command."""
    if (channel := _native_audio_channel(hass, connection, msg)) is None:
        return
    try:
        completed = channel.complete(
            msg["command_id"],
            msg["state"],
            None if msg["success"] else msg.get("error", "command_failed"),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_state", str(err))
        return
    if not completed:
        connection.send_error(
            msg["id"], "expired_command", "Command is no longer pending"
        )
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "mobile_app/push_notification_channel",
        probatio.Required("webhook_id"): str,
        probatio.Optional("support_confirm", default=False): bool,
    }
)
@_ensure_webhook_access
@websocket_api.async_response
async def handle_push_notification_channel(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Set up a direct push notification channel."""
    webhook_id = msg["webhook_id"]
    registered_channels: dict[str, PushChannel] = hass.data[DOMAIN][DATA_PUSH_CHANNEL]

    if webhook_id in registered_channels:
        await registered_channels[webhook_id].async_teardown()

    @callback
    def on_channel_teardown():
        """Handle teardown."""
        if registered_channels.get(webhook_id) == channel:
            registered_channels.pop(webhook_id)

    channel = registered_channels[webhook_id] = PushChannel(
        hass,
        webhook_id,
        msg["support_confirm"],
        lambda data: connection.send_message(
            websocket_api.messages.event_message(msg["id"], data)
        ),
        on_channel_teardown,
    )

    connection.subscriptions[msg["id"]] = lambda: hass.async_create_task(
        channel.async_teardown()
    )
    connection.send_result(msg["id"])
