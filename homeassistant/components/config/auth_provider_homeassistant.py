"""Offer API to configure the Home Assistant auth provider."""

import asyncio
from typing import Any

import probatio

from homeassistant.auth import CredentialsExistError
from homeassistant.auth.providers import InvalidStepUpError, homeassistant as auth_ha
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.util.hass_dict import HassKey

# Held by the commands adding, removing or renaming a username, so the
# rollback of a failed create can't remove a username taken over meanwhile.
USERNAME_LOCK: HassKey[asyncio.Lock] = HassKey(
    "config_auth_provider_homeassistant_username_lock"
)


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Enable the Home Assistant views."""
    hass.data[USERNAME_LOCK] = asyncio.Lock()
    websocket_api.async_register_command(hass, websocket_create)
    websocket_api.async_register_command(hass, websocket_delete)
    websocket_api.async_register_command(hass, websocket_change_password)
    websocket_api.async_register_command(hass, websocket_admin_change_password)
    websocket_api.async_register_command(hass, websocket_admin_change_username)
    return True


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/auth_provider/homeassistant/create",
        probatio.Required("user_id"): str,
        probatio.Required("username"): str,
        probatio.Required("password"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_create(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create credentials and attach to a user."""
    provider = auth_ha.async_get_provider(hass)

    if (user := await hass.auth.async_get_user(msg["user_id"])) is None:
        connection.send_error(msg["id"], "not_found", "User not found")
        return

    if user.system_generated:
        connection.send_error(
            msg["id"],
            "system_generated",
            "Cannot add credentials to a system generated user.",
        )
        return

    if user.is_owner and not connection.user.is_owner:
        raise Unauthorized(context=connection.context(msg))

    # Serialized, so a password that loses to a concurrent create is never
    # stored, not even until it is removed again.
    async with hass.data[USERNAME_LOCK]:
        # Checked up front to not store a password that can't be linked.
        if not hass.auth.async_can_link_credentials(user, provider):
            connection.send_error(
                msg["id"],
                "credentials_exist",
                "User already has credentials for this provider",
            )
            return

        hashed_password = await provider.async_hash_password(msg["password"])
        # Checked before linking, so a taken username doesn't get linked.
        provider.async_validate_new_username(msg["username"])
        credentials = await provider.async_get_or_create_credentials(
            {"username": msg["username"]}
        )
        try:
            await hass.auth.async_link_user(user, credentials)
        except CredentialsExistError:
            # Linked by another way than this command in the meantime.
            connection.send_error(
                msg["id"],
                "credentials_exist",
                "User already has credentials for this provider",
            )
            return

        # Added only once linked, so no sign in can get a code for a password
        # that is removed again.
        try:
            await provider.async_add_hashed_auth(msg["username"], hashed_password)
        except BaseException:
            await hass.auth.async_remove_credentials(credentials)
            raise

    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/auth_provider/homeassistant/delete",
        probatio.Required("username"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete username and related credential."""
    provider = auth_ha.async_get_provider(hass)
    async with hass.data[USERNAME_LOCK]:
        credentials = await provider.async_get_or_create_credentials(
            {"username": msg["username"]}
        )

        # if not new, an existing credential exists.
        # Removing the credential will also remove the auth.
        if not credentials.is_new:
            user = await hass.auth.async_get_user_by_credentials(credentials)
            if user is not None and user.is_owner:
                connection.send_error(
                    msg["id"],
                    "cannot_delete_owner_credentials",
                    "Unable to delete the credentials of the owner",
                )
                return

            # Deleting the password of this session ends it, so that waits for
            # the result.
            with connection.async_defer_auth_close():
                await hass.auth.async_remove_credentials(credentials)
                connection.send_result(msg["id"])
            return

        await provider.async_remove_auth(msg["username"])

    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "config/auth_provider/homeassistant/change_password",
        probatio.Required("current_password"): str,
        probatio.Required("new_password"): str,
    }
)
@websocket_api.async_response
async def websocket_change_password(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change current user password."""
    if (user := connection.user) is None:
        connection.send_error(msg["id"], "user_not_found", "User not found")  # type: ignore[unreachable]
        return

    provider = auth_ha.async_get_provider(hass)

    if (username := provider.async_get_username(user)) is None:
        connection.send_error(
            msg["id"], "credentials_not_found", "Credentials not found"
        )
        return

    try:
        await provider.async_verify_step_up(
            user, {"password": msg["current_password"]}, None
        )
    except InvalidStepUpError:
        connection.send_error(
            msg["id"], "invalid_current_password", "Invalid current password"
        )
        return

    await provider.async_change_password(username, msg["new_password"])

    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        probatio.Required(
            "type"
        ): "config/auth_provider/homeassistant/admin_change_password",
        probatio.Required("user_id"): str,
        probatio.Required("password"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_admin_change_password(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change password of any user."""
    if not connection.user.is_owner:
        raise Unauthorized(context=connection.context(msg))

    if (user := await hass.auth.async_get_user(msg["user_id"])) is None:
        connection.send_error(msg["id"], "user_not_found", "User not found")
        return

    provider = auth_ha.async_get_provider(hass)

    if (username := provider.async_get_username(user)) is None:
        connection.send_error(
            msg["id"], "credentials_not_found", "Credentials not found"
        )
        return

    await provider.async_change_password(username, msg["password"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        probatio.Required(
            "type"
        ): "config/auth_provider/homeassistant/admin_change_username",
        probatio.Required("user_id"): str,
        probatio.Required("username"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_admin_change_username(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change the username for any user."""
    if not connection.user.is_owner:
        raise Unauthorized(context=connection.context(msg))

    if (user := await hass.auth.async_get_user(msg["user_id"])) is None:
        connection.send_error(msg["id"], "user_not_found", "User not found")
        return

    provider = auth_ha.async_get_provider(hass)
    async with hass.data[USERNAME_LOCK]:
        found_credential = None
        for credential in user.credentials:
            if credential.auth_provider_type == provider.type:
                found_credential = credential
                break

        if found_credential is None:
            connection.send_error(
                msg["id"], "credentials_not_found", "Credentials not found"
            )
            return

        await provider.async_change_username(found_credential, msg["username"])
    connection.send_result(msg["id"])
