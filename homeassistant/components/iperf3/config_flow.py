"""Config flow for the Iperf3 integration."""

import logging
from typing import TYPE_CHECKING, Any, override

from iperf3 import Client
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_PARALLEL,
    CONF_PORT,
    CONF_PROTOCOL,
    UnitOfTime,
)
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_DURATION,
    DEFAULT_DURATION,
    DEFAULT_PARALLEL,
    DEFAULT_PORT,
    DEFAULT_PROTOCOL,
    DOMAIN,
    PROTOCOLS,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): probatio.Hostname(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
        probatio.Required(CONF_DURATION, default=DEFAULT_DURATION): probatio.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=5,
                    max=10,
                    step=1,
                    unit_of_measurement=UnitOfTime.SECONDS,
                    mode=NumberSelectorMode.SLIDER,
                )
            ),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_PARALLEL, default=DEFAULT_PARALLEL): probatio.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=20,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                )
            ),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_PROTOCOL, default=DEFAULT_PROTOCOL): SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=proto, label=proto.upper())
                    for proto in PROTOCOLS
                ],
                mode=SelectSelectorMode.LIST,
            )
        ),
    }
)

ERR_SERVER_BUSY = "the server is busy running a test. try again later"


def validate_input(data: dict[str, Any]) -> dict[str, str]:
    """Validate the user input allows us to connect."""
    client = Client()
    client.server_hostname = data[CONF_HOST]
    client.port = data[CONF_PORT]
    client.duration = 1  # Use the minimum duration for the connection test.
    client.protocol = data[CONF_PROTOCOL]

    try:
        result = client.run()
    except Exception:
        _LOGGER.exception("Unexpected exception")
        return {"base": "unknown"}

    if TYPE_CHECKING:
        assert result

    if result.error is not None:
        _LOGGER.debug(result.error)
        if result.error == ERR_SERVER_BUSY:
            return {"base": "server_busy"}
        return {"base": "cannot_connect"}
    return {}


class Iperf3ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Iperf3."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match(
                {
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_PORT: user_input[CONF_PORT],
                }
            )
            errors = await self.hass.async_add_executor_job(validate_input, user_input)
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_HOST], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import config from yaml."""

        self._async_abort_entries_match(
            {
                CONF_HOST: import_data[CONF_HOST],
                CONF_PORT: import_data.get(CONF_PORT, DEFAULT_PORT),
            }
        )

        return self.async_create_entry(
            title=import_data[CONF_HOST],
            data=import_data,
        )
