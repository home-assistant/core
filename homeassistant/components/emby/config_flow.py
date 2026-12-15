"""Config flow for the Emby integration."""

from typing import Any, override

import probatio
from pyemby import EmbyAuthError, EmbyConnectionError, EmbyError, EmbyServer

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DEFAULT_PORT, DEFAULT_SSL, DEFAULT_SSL_PORT, DOMAIN, LOGGER

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.All(
            NumberSelector(
                NumberSelectorConfig(min=1, max=65535, mode=NumberSelectorMode.BOX)
            ),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_SSL, default=DEFAULT_SSL): BooleanSelector(),
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


class EmbyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Emby."""

    async def _async_validate(self, data: dict[str, Any]) -> dict[str, Any] | str:
        """Return the server info, or the error key if it can't be fetched."""
        emby = EmbyServer(
            data[CONF_HOST],
            data[CONF_API_KEY],
            data[CONF_PORT],
            data[CONF_SSL],
            session=async_get_clientsession(self.hass),
        )
        try:
            return await emby.get_server_info()
        except EmbyAuthError:
            return "invalid_auth"
        except EmbyConnectionError:
            return "cannot_connect"
        except EmbyError:
            LOGGER.exception("Unexpected error fetching the Emby server info")
            return "unknown"

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            info = await self._async_validate(user_input)
            if isinstance(info, str):
                errors["base"] = info
            else:
                await self.async_set_unique_id(info["Id"])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=info.get("ServerName") or user_input[CONF_HOST],
                    data=user_input,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the Emby YAML platform configuration."""
        ssl: bool = import_data[CONF_SSL]
        data = {
            CONF_HOST: import_data[CONF_HOST],
            CONF_PORT: import_data.get(CONF_PORT)
            or (DEFAULT_SSL_PORT if ssl else DEFAULT_PORT),
            CONF_SSL: ssl,
            CONF_API_KEY: import_data[CONF_API_KEY],
        }
        self._async_abort_entries_match(
            {CONF_HOST: data[CONF_HOST], CONF_PORT: data[CONF_PORT]}
        )
        info = await self._async_validate(data)
        if isinstance(info, str):
            return self.async_abort(reason=info)
        await self.async_set_unique_id(info["Id"])
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=info.get("ServerName") or data[CONF_HOST], data=data
        )
