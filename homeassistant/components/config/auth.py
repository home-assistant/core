"""Offer API to configure Home Assistant auth."""

from functools import partial
import logging
from typing import Any

import probatio

from homeassistant.auth import InvalidAuthError
from homeassistant.auth.models import User
from homeassistant.components import websocket_api
from homeassistant.components.http.auth_util import async_user_not_allowed_do_auth
from homeassistant.core import Context, HomeAssistant, callback

_LOGGER = logging.getLogger(__name__)

EVENT_USER_IMPERSONATED = "user_impersonated"
EVENT_USER_IMPERSONATION_ENDED = "user_impersonation_ended"


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Enable the Home Assistant views."""
    websocket_api.async_register_command(hass, websocket_list)
    websocket_api.async_register_command(hass, websocket_delete)
    websocket_api.async_register_command(hass, websocket_create)
    websocket_api.async_register_command(hass, websocket_update)
    websocket_api.async_register_command(hass, websocket_impersonate)
    return True


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "config/auth/list"})
@websocket_api.async_response
async def websocket_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return a list of users."""
    result = [_user_info(u) for u in await hass.auth.async_get_users()]

    connection.send_message(websocket_api.result_message(msg["id"], result))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "config/auth/delete", probatio.Required("user_id"): str}
)
@websocket_api.async_response
async def websocket_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a user."""
    if msg["user_id"] == connection.user.id:
        connection.send_message(
            websocket_api.error_message(
                msg["id"], "no_delete_self", "Unable to delete your own account"
            )
        )
        return

    if not (user := await hass.auth.async_get_user(msg["user_id"])):
        connection.send_message(
            websocket_api.error_message(msg["id"], "not_found", "User not found")
        )
        return

    if user.system_generated:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "cannot_modify_system_generated",
                "Unable to delete system generated users.",
            )
        )
        return

    if user.is_owner:
        connection.send_message(
            websocket_api.error_message(
                msg["id"], "cannot_delete_owner", "Unable to delete the owner"
            )
        )
        return

    await hass.auth.async_remove_user(user)

    connection.send_message(websocket_api.result_message(msg["id"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/auth/create",
        probatio.Required("name"): str,
        probatio.Optional("group_ids"): [str],
        probatio.Optional("local_only"): bool,
    }
)
@websocket_api.async_response
async def websocket_create(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create a user."""
    user = await hass.auth.async_create_user(
        msg["name"], group_ids=msg.get("group_ids"), local_only=msg.get("local_only")
    )

    connection.send_message(
        websocket_api.result_message(msg["id"], {"user": _user_info(user)})
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/auth/update",
        probatio.Required("user_id"): str,
        probatio.Optional("name"): str,
        probatio.Optional("is_active"): bool,
        probatio.Optional("group_ids"): [str],
        probatio.Optional("local_only"): bool,
    }
)
@websocket_api.async_response
async def websocket_update(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update a user."""
    if not (user := await hass.auth.async_get_user(msg.pop("user_id"))):
        connection.send_message(
            websocket_api.error_message(
                msg["id"], websocket_api.ERR_NOT_FOUND, "User not found"
            )
        )
        return

    if user.system_generated:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "cannot_modify_system_generated",
                "Unable to update system generated users.",
            )
        )
        return

    if user.is_owner and msg.get("is_active") is False:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "cannot_deactivate_owner",
                "Unable to deactivate owner.",
            )
        )
        return

    msg.pop("type")
    msg_id = msg.pop("id")

    try:
        await hass.auth.async_update_user(user, **msg)
    except ValueError as err:
        connection.send_error(msg_id, websocket_api.ERR_INVALID_FORMAT, str(err))
        return

    connection.send_message(
        websocket_api.result_message(msg_id, {"user": _user_info(user)})
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/auth/impersonate",
        probatio.Required("user_id"): str,
    }
)
@websocket_api.async_response
async def websocket_impersonate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create a short-lived refresh token to impersonate a user."""
    if (
        not connection.refresh_token_id
        or not (
            current := hass.auth.async_get_refresh_token(connection.refresh_token_id)
        )
        or current.client_id is None
    ):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_ALLOWED,
            "Unable to impersonate without a login session",
        )
        return

    if current.impersonator_user_id:
        connection.send_error(
            msg["id"],
            "already_impersonating",
            "Unable to impersonate while impersonating",
        )
        return

    if msg["user_id"] == connection.user.id:
        connection.send_error(
            msg["id"], "no_impersonate_self", "Unable to impersonate yourself"
        )
        return

    if not (user := await hass.auth.async_get_user(msg["user_id"])):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "User not found")
        return

    if user.system_generated:
        connection.send_error(
            msg["id"],
            "cannot_impersonate_system_generated",
            "Unable to impersonate system generated users",
        )
        return

    if user.is_owner:
        connection.send_error(
            msg["id"], "cannot_impersonate_owner", "Unable to impersonate the owner"
        )
        return

    if not user.is_active:
        connection.send_error(
            msg["id"], "user_inactive", "Unable to impersonate inactive users"
        )
        return

    if connection.user.local_only and not user.local_only:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_ALLOWED,
            "Local only users can only impersonate local only users",
        )
        return

    if error := async_user_not_allowed_do_auth(hass, user):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_ALLOWED, error)
        return

    impersonator = connection.user
    refresh_token = await hass.auth.async_create_refresh_token(
        user,
        current.client_id,
        credential=current.credential,
        impersonator=impersonator,
    )
    try:
        access_token = hass.auth.async_create_access_token(
            refresh_token, connection.remote
        )
    except InvalidAuthError as err:
        hass.auth.async_remove_refresh_token(refresh_token)
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, str(err))
        return

    unsub_session_revoked = hass.auth.async_register_revoke_token_callback(
        current.id, partial(hass.auth.async_remove_refresh_token, refresh_token)
    )
    event_data = {
        "user_id": user.id,
        "user_name": user.name,
        "impersonator_user_id": impersonator.id,
        "impersonator_name": impersonator.name,
    }
    _LOGGER.info("%s started impersonating %s", impersonator.name, user.name)
    hass.bus.async_fire(
        EVENT_USER_IMPERSONATED, event_data, context=connection.context(msg)
    )

    @callback
    def impersonation_ended() -> None:
        if hass.auth.async_get_refresh_token(current.id):
            unsub_session_revoked()
        _LOGGER.info("%s stopped impersonating %s", impersonator.name, user.name)
        hass.bus.async_fire(
            EVENT_USER_IMPERSONATION_ENDED,
            event_data,
            context=Context(user_id=impersonator.id),
        )

    hass.auth.async_register_revoke_token_callback(
        refresh_token.id, impersonation_ended
    )
    connection.send_result(
        msg["id"],
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "refresh_token": refresh_token.token,
            "expires_in": int(refresh_token.access_token_expiration.total_seconds()),
        },
    )


def _user_info(user: User) -> dict[str, Any]:
    """Format a user."""

    ha_username = next(
        (
            cred.data.get("username")
            for cred in user.credentials
            if cred.auth_provider_type == "homeassistant"
        ),
        None,
    )

    return {
        "id": user.id,
        "username": ha_username,
        "name": user.name,
        "is_owner": user.is_owner,
        "is_active": user.is_active,
        "local_only": user.local_only,
        "system_generated": user.system_generated,
        "group_ids": [group.id for group in user.groups],
        "credentials": [{"type": c.auth_provider_type} for c in user.credentials],
    }
