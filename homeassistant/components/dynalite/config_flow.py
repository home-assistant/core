"""Config flow to configure Dynalite hub."""

import asyncio
from contextlib import suppress
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import config_validation as cv

from .const import DEFAULT_PORT, DOMAIN, LOGGER

CONNECT_TIMEOUT = 10


class DynaliteFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a Dynalite config flow."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step when user initializes a integration."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST]
            port = user_input[CONF_PORT]
            self._abort_if_configured(host, port)
            if await _async_can_connect(host, port):
                # A reconfigure flow can have taken the address while connecting
                self._abort_if_configured(host, port)
                LOGGER.debug("Creating entry for the bridge - %s", user_input)
                return self.async_create_entry(title=host, data=user_input)
            errors["base"] = "cannot_connect"

        schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST): cv.string,
                probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    def _abort_if_configured(self, host: str, port: int) -> None:
        """Abort if another entry uses this address. Old entries can lack a port."""
        if any(
            (host, port)
            == (entry.data[CONF_HOST], entry.data.get(CONF_PORT, DEFAULT_PORT))
            for entry in self._async_current_entries()
            if entry.entry_id != self.context.get("entry_id")
        ):
            raise AbortFlow("already_configured")

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the gateway's host or port."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST]
            port = user_input[CONF_PORT]
            if await _async_can_connect(host, port):
                # Checked after connecting, so no other flow can take it first
                self._abort_if_configured(host, port)
                # Keep a title the user chose, but follow the host if it is the default
                title = host if entry.title == entry.data[CONF_HOST] else entry.title
                data_updates = {CONF_HOST: host, CONF_PORT: port}
                # The update listener is only registered after a successful setup
                if entry.update_listeners:
                    return self.async_update_and_abort(
                        entry, title=title, data_updates=data_updates
                    )
                return self.async_update_reload_and_abort(
                    entry, title=title, data_updates=data_updates
                )
            errors["base"] = "cannot_connect"

        schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST): cv.string,
                probatio.Required(CONF_PORT): probatio.Port(),
            }
        )
        suggested = user_input or {
            CONF_HOST: entry.data[CONF_HOST],
            CONF_PORT: entry.data.get(CONF_PORT, DEFAULT_PORT),
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )


async def _async_can_connect(host: str, port: int) -> bool:
    """Check that the gateway accepts a TCP connection, then close it."""
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            _, writer = await asyncio.open_connection(host, port)
    # A malformed host name raises UnicodeError, which is a ValueError
    except OSError, TimeoutError, ValueError:
        LOGGER.debug("Unable to connect to %s:%s", host, port)
        return False
    writer.close()
    with suppress(OSError):
        await writer.wait_closed()
    return True
