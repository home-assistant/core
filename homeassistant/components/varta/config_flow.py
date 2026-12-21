"""Config flow for the VARTA integration."""

from typing import Any, override

import probatio
from pyvartapulseneo import ModbusClient, VartaError

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST

from .const import DOMAIN, MODEL

STEP_USER_DATA_SCHEMA = probatio.Schema({probatio.Required(CONF_HOST): str})


class VartaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for VARTA."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = ModbusClient(user_input[CONF_HOST])
            try:
                data = await client.read()
            except VartaError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(data.serial)
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST]}
                )
                return self.async_create_entry(title=f"VARTA {MODEL}", data=user_input)
            finally:
                await client.close()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )
