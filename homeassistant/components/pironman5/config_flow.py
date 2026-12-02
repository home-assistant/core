"""Config flow for Pironman 5."""

from typing import Any, override

from pironman import PironmanClient, PironmanError
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .helpers import has_measurements

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=34001): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=65535)
        ),
    }
)


class PironmanConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Pironman 5."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user configuration step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                client = PironmanClient(
                    user_input[CONF_HOST],
                    async_get_clientsession(self.hass),
                    port=user_input[CONF_PORT],
                )
            except ValueError:
                errors["base"] = "invalid_host"
            else:
                try:
                    metadata = await client.async_get_device_metadata()
                    identity = await client.async_get_device_identity()
                    data = await client.async_get_data()
                except PironmanError:
                    errors["base"] = "cannot_connect"
                else:
                    if identity is None:
                        errors["base"] = "missing_identity"
                    elif metadata.model_id != "pironman5-max":
                        errors["base"] = "unsupported_device"
                    elif not has_measurements(data):
                        errors["base"] = "invalid_data"
                    else:
                        await self.async_set_unique_id(identity)
                        self._abort_if_unique_id_configured()

                        return self.async_create_entry(
                            title=f"{metadata.name} ({user_input[CONF_HOST]})",
                            data=user_input,
                        )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )
