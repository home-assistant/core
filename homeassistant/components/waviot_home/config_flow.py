"""Config flow for the WAVIoT HOME integration."""

from typing import Any, override

import aiohttp
from aiowaviot_home import WaviotApiError, WaviotAuthError, WaviotClient
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_JWT, CONF_REFRESH_TOKEN, DOMAIN, LOGGER

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(CONF_PASSWORD): str,
    }
)


class WaviotConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for WAVIoT HOME."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the account credentials step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
            self._abort_if_unique_id_configured()

            client = WaviotClient(async_get_clientsession(self.hass))
            try:
                tokens = await client.authorize(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except WaviotAuthError:
                errors["base"] = "invalid_auth"
            except WaviotApiError, aiohttp.ClientError, TimeoutError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=user_input[CONF_USERNAME],
                    data={
                        **user_input,
                        CONF_JWT: tokens.jwt,
                        CONF_REFRESH_TOKEN: tokens.refresh,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )
