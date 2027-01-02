"""Config flow for the Iperf3 integration."""

import logging
from typing import TYPE_CHECKING, Any, override

from iperf3 import Client, TestResult
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import (
    CONF_HOST,
    CONF_PARALLEL,
    CONF_PORT,
    CONF_PROTOCOL,
    UnitOfTime,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import Iperf3ConfigEntry, async_run_exclusively, clear_frames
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
    }
)
OPTIONS_SCHEMA = probatio.Schema(
    {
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


def _run_connection_test(data: dict[str, Any]) -> TestResult | None:
    """Run a short test with a new client."""
    client = Client()
    client.server_hostname = data[CONF_HOST]
    client.port = data[CONF_PORT]
    client.duration = 1  # Use the minimum duration for the connection test.
    client.protocol = DEFAULT_PROTOCOL
    return client.run()


def validate_input(data: dict[str, Any]) -> dict[str, str]:
    """Validate the user input allows us to connect."""
    try:
        result = _run_connection_test(data)
    except Exception as err:
        clear_frames(err)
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
            self._async_abort_entries_match(user_input)
            errors = await async_run_exclusively(self.hass, validate_input, user_input)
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

        data = {
            CONF_HOST: import_data[CONF_HOST],
            CONF_PORT: import_data[CONF_PORT],
        }
        options = {
            CONF_DURATION: import_data[CONF_DURATION],
            CONF_PARALLEL: import_data[CONF_PARALLEL],
            CONF_PROTOCOL: import_data[CONF_PROTOCOL],
        }
        self._async_abort_entries_match(data)

        errors = await async_run_exclusively(self.hass, validate_input, data)

        if not errors or errors["base"] == "server_busy":
            return self.async_create_entry(
                title=data[CONF_HOST], data=data, options=options
            )
        return self.async_abort(reason=errors["base"])

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: Iperf3ConfigEntry) -> OptionsFlowHandler:
        """Get the options flow for this handler."""
        return OptionsFlowHandler()


class OptionsFlowHandler(OptionsFlow):
    """Handle options flow."""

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
