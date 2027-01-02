"""Config flow for qBittorrent."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    LoginFailed,
    Unauthorized401Error,
)

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_API_KEY,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)

from .const import DEFAULT_NAME, DEFAULT_URL, DOMAIN
from .helpers import get_host_and_port, setup_client

_LOGGER = logging.getLogger(__name__)

PASSWORD_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL, default=DEFAULT_URL): str,
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Optional(CONF_VERIFY_SSL, default=True): bool,
    }
)

API_KEY_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL, default=DEFAULT_URL): str,
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
        probatio.Optional(CONF_VERIFY_SSL, default=True): bool,
    }
)

REAUTH_PASSWORD_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)

REAUTH_API_KEY_SCHEMA = probatio.Schema(
    {probatio.Required(probatio.Secret(CONF_API_KEY)): str}
)


class QbittorrentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for the qBittorrent integration."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose how to log in."""
        return self.async_show_menu(
            step_id="user", menu_options=["password_auth", "api_key_auth"]
        )

    async def async_step_password_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in with a username and password."""
        return await self._async_step_credentials(
            "password_auth", PASSWORD_DATA_SCHEMA, user_input
        )

    async def async_step_api_key_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in with an API key."""
        return await self._async_step_credentials(
            "api_key_auth", API_KEY_DATA_SCHEMA, user_input
        )

    async def _async_step_credentials(
        self,
        step_id: str,
        data_schema: probatio.Schema,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Check the credentials and create the entry."""
        errors = {}

        if user_input is not None:
            self._async_abort_entries_match({CONF_URL: user_input[CONF_URL]})
            errors = await self._async_check_credentials(user_input)
            if not errors:
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)

        schema = self.add_suggested_values_to_schema(data_schema, user_input)
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for new credentials when the stored ones are rejected."""
        if CONF_API_KEY in entry_data:
            return await self.async_step_reauth_api_key()
        return await self.async_step_reauth_password()

    async def async_step_reauth_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new username and password."""
        return await self._async_step_reauth_credentials(
            "reauth_password", REAUTH_PASSWORD_SCHEMA, user_input
        )

    async def async_step_reauth_api_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key."""
        return await self._async_step_reauth_credentials(
            "reauth_api_key", REAUTH_API_KEY_SCHEMA, user_input
        )

    async def _async_step_reauth_credentials(
        self,
        step_id: str,
        data_schema: probatio.Schema,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Check the new credentials and update the entry."""
        errors = {}
        entry = self._get_reauth_entry()

        if user_input is not None:
            errors = await self._async_check_credentials({**entry.data, **user_input})
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        suggested_values = user_input or {CONF_USERNAME: entry.data.get(CONF_USERNAME)}
        schema = self.add_suggested_values_to_schema(data_schema, suggested_values)
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            description_placeholders={"host": get_host_and_port(entry.data[CONF_URL])},
            errors=errors,
        )

    async def _async_check_credentials(self, data: dict[str, Any]) -> dict[str, str]:
        """Return the errors to show for the credentials."""
        try:
            await self.hass.async_add_executor_job(setup_client, data)
        except LoginFailed, Forbidden403Error, Unauthorized401Error:
            return {"base": "invalid_auth"}
        except APIConnectionError:
            return {"base": "cannot_connect"}
        return {}
