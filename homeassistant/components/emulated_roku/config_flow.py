"""Config flow to configure emulated_roku component."""

from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback

from .const import CONF_LISTEN_PORT, DEFAULT_NAME, DEFAULT_PORT, DOMAIN


@callback
def configured_servers(hass: HomeAssistant) -> set[str]:
    """Return a set of the configured servers."""
    return {
        entry.data.get(CONF_NAME, entry.title)
        for entry in hass.config_entries.async_entries(DOMAIN)
    }


@callback
def default_server_name(hass: HomeAssistant) -> str:
    """Return the first unused default server name."""
    servers = configured_servers(hass)
    if DEFAULT_NAME not in servers:
        return DEFAULT_NAME

    suffix = 2
    while f"{DEFAULT_NAME} {suffix}" in servers:
        suffix += 1
    return f"{DEFAULT_NAME} {suffix}"


class EmulatedRokuFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle an emulated_roku config flow."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}

        if user_input is not None:
            name = user_input.get(CONF_NAME) or default_server_name(self.hass)
            data = (
                {**user_input, CONF_NAME: name}
                if CONF_NAME in user_input
                else user_input
            )
            return self.async_create_entry(title=name, data=data)

        servers_num = len(configured_servers(self.hass))

        if servers_num:
            default_port = DEFAULT_PORT + servers_num
        else:
            default_port = DEFAULT_PORT

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LISTEN_PORT, default=default_port
                    ): probatio.Coerce(int),
                }
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle a flow import."""
        name = import_data.get(CONF_NAME, DEFAULT_NAME)
        if name in configured_servers(self.hass):
            return self.async_abort(reason="already_configured")
        return await self.async_step_user(import_data)
