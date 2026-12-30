"""Config flow for duotecno integration."""

import logging
from typing import Any, override

from duotecno.controller import PyDuotecno
from duotecno.exceptions import InvalidPassword
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Required(CONF_PORT): int,
    }
)


class DuoTecnoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for duotecno."""

    VERSION = 1
    MINOR_VERSION = 2

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            controller = PyDuotecno(session=async_get_clientsession(self.hass))
            try:
                await controller.connect(
                    user_input[CONF_HOST],
                    user_input[CONF_PORT],
                    user_input[CONF_PASSWORD],
                    True,
                )
                await controller.fetch_gateway_info()
            except OSError:
                errors["base"] = "cannot_connect"
            except InvalidPassword:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            finally:
                await controller.disconnect()
            if not errors:
                if gateway_id := controller.gateway_id:
                    await self.async_set_unique_id(gateway_id)
                    self._abort_if_unique_id_configured(updates=user_input)
                # Gateways without an address, and entries that have none yet,
                # are matched on their address.
                for entry in self._async_current_entries(include_ignore=False):
                    if (
                        (gateway_id is None or entry.unique_id is None)
                        and entry.data[CONF_HOST] == user_input[CONF_HOST]
                        and entry.data[CONF_PORT] == user_input[CONF_PORT]
                    ):
                        return self.async_update_reload_and_abort(
                            entry,
                            data_updates=user_input,
                            reason="already_configured",
                        )
                return self.async_create_entry(
                    title=f"{user_input[CONF_HOST]}", data=user_input
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )
