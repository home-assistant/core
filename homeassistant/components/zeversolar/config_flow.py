"""Config flow for zeversolar integration."""

import logging
from typing import Any, override

import probatio
import zeversolar

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): cv.string,
    },
)


class ZeverSolarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for zeversolar."""

    VERSION = 1

    async def _async_get_data(
        self, host: str
    ) -> tuple[zeversolar.ZeverSolarData | None, dict[str, str]]:
        """Validate host by fetching inverter data."""
        errors: dict[str, str] = {}
        try:
            client = zeversolar.ZeverSolarClient(host=host)
            data = await self.hass.async_add_executor_job(client.get_data)
        except ValueError, zeversolar.ZeverSolarHTTPNotFound:
            errors["base"] = "invalid_host"
        except (
            zeversolar.ZeverSolarHTTPError,
            zeversolar.ZeverSolarConnectionError,
        ):
            errors["base"] = "cannot_connect"
        except zeversolar.ZeverSolarTimeout:
            errors["base"] = "timeout_connect"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            return data, errors
        return None, errors

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=STEP_USER_DATA_SCHEMA
            )

        data, errors = await self._async_get_data(user_input[CONF_HOST])
        if data is not None:
            await self.async_set_unique_id(data.serial_number)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Zeversolar", data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of an existing entry."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            data, errors = await self._async_get_data(user_input[CONF_HOST])
            if data is not None:
                await self.async_set_unique_id(data.serial_number)
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates={CONF_HOST: user_input[CONF_HOST]},
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                {
                    CONF_HOST: user_input[CONF_HOST]
                    if user_input is not None
                    else reconfigure_entry.data[CONF_HOST]
                },
            ),
            errors=errors,
        )
