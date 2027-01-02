"""Config flow for Overseerr."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from python_overseerr import (
    OverseerrAuthenticationError,
    OverseerrClient,
    OverseerrError,
)
from yarl import URL

from homeassistant.components.webhook import async_generate_id
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_URL,
    CONF_WEBHOOK_ID,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_MANAGE_WEBHOOK, DOMAIN
from .coordinator import OverseerrConfigEntry

OPTIONS_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_MANAGE_WEBHOOK, default=True): bool}
)


class OverseerrConfigFlow(ConfigFlow, domain=DOMAIN):
    """Overseerr config flow."""

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: OverseerrConfigEntry,
    ) -> OverseerrOptionsFlow:
        """Get the options flow for this handler."""
        return OverseerrOptionsFlow()

    async def _check_connection(
        self, host: str, port: int, ssl: bool, api_key: str
    ) -> str | None:
        """Check if we can connect to the Overseerr instance."""
        client = OverseerrClient(
            host,
            port,
            api_key,
            ssl=ssl,
            session=async_get_clientsession(self.hass),
        )
        try:
            await client.get_request_count()
        except OverseerrAuthenticationError:
            return "invalid_auth"
        except OverseerrError:
            return "cannot_connect"
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}
        if user_input:
            url = URL(user_input[CONF_URL])
            if (host := url.host) is None:
                errors[CONF_URL] = "invalid_host"
            else:
                self._async_abort_entries_match({CONF_HOST: host})
                port = url.port
                assert port
                error = await self._check_connection(
                    host, port, url.scheme == "https", user_input[CONF_API_KEY]
                )
                if error:
                    errors["base"] = error
                else:
                    if self.source == SOURCE_USER:
                        return self.async_create_entry(
                            title="Seerr",
                            data={
                                CONF_HOST: host,
                                CONF_PORT: port,
                                CONF_SSL: url.scheme == "https",
                                CONF_API_KEY: user_input[CONF_API_KEY],
                                CONF_WEBHOOK_ID: async_generate_id(),
                            },
                            options={
                                CONF_MANAGE_WEBHOOK: user_input[CONF_MANAGE_WEBHOOK]
                            },
                        )
                    reconfigure_entry = self._get_reconfigure_entry()
                    return self.async_update_reload_and_abort(
                        reconfigure_entry,
                        data={
                            **reconfigure_entry.data,
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_SSL: url.scheme == "https",
                            CONF_API_KEY: user_input[CONF_API_KEY],
                        },
                    )
        schema: dict[probatio.Marker, Any] = {
            probatio.Required(CONF_URL): str,
            probatio.Required(probatio.Secret(CONF_API_KEY)): str,
        }
        if self.source == SOURCE_USER:
            # Keep the choice when the form is shown again after an error
            manage_webhook = (user_input or {}).get(CONF_MANAGE_WEBHOOK, True)
            schema[probatio.Required(CONF_MANAGE_WEBHOOK, default=manage_webhook)] = (
                bool
            )
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(schema),
            errors=errors,
        )

    async def async_step_reauth(
        self, user_input: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-auth."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle re-auth confirmation."""
        errors: dict[str, str] = {}
        if user_input:
            entry = self._get_reauth_entry()
            error = await self._check_connection(
                entry.data[CONF_HOST],
                entry.data[CONF_PORT],
                entry.data[CONF_SSL],
                user_input[CONF_API_KEY],
            )
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_API_KEY: user_input[CONF_API_KEY]},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_API_KEY)): str}
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reconfiguration."""
        return await self.async_step_user()


class OverseerrOptionsFlow(OptionsFlowWithReload):
    """Handle the Overseerr options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
