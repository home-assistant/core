"""Config flow for qBittorrent."""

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
from .helpers import setup_client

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
            try:
                await self.hass.async_add_executor_job(setup_client, user_input)
            except LoginFailed, Forbidden403Error, Unauthorized401Error:
                errors = {"base": "invalid_auth"}
            except APIConnectionError:
                errors = {"base": "cannot_connect"}
            else:
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)

        schema = self.add_suggested_values_to_schema(data_schema, user_input)
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors)
