"""Config flow for EnergyZero integration."""

from typing import Any, override

from energyzero import EnergyZero, EnergyZeroConnectionError, EnergyZeroError
import probatio

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ELECTRICITY_PRICE_INTERVAL,
    DEFAULT_ELECTRICITY_PRICE_INTERVAL,
    DOMAIN,
    ELECTRICITY_INTERVALS,
)
from .coordinator import EnergyZeroConfigEntry


class EnergyZeroFlowHandler(ConfigFlow, domain=DOMAIN):
    """Config flow for EnergyZero integration."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: EnergyZeroConfigEntry,
    ) -> EnergyZeroOptionsFlow:
        """Return the options flow."""
        return EnergyZeroOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = EnergyZero(session=async_get_clientsession(self.hass))
            now = dt_util.now()
            try:
                await client.get_electricity_prices(
                    start_date=now.date(),
                    interval=ELECTRICITY_INTERVALS[DEFAULT_ELECTRICITY_PRICE_INTERVAL],
                    local_tz=now.tzinfo,
                )
            except EnergyZeroConnectionError:
                errors["base"] = "cannot_connect"
            except EnergyZeroError:
                errors["base"] = "cannot_fetch_prices"
            else:
                return self.async_create_entry(title="EnergyZero", data={})

        return self.async_show_form(step_id="user", errors=errors)


class EnergyZeroOptionsFlow(OptionsFlowWithReload):
    """Manage EnergyZero options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the electricity price interval."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(
                            CONF_ELECTRICITY_PRICE_INTERVAL,
                            default=DEFAULT_ELECTRICITY_PRICE_INTERVAL,
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=list(ELECTRICITY_INTERVALS),
                                translation_key=CONF_ELECTRICITY_PRICE_INTERVAL,
                            )
                        ),
                    }
                ),
                self.config_entry.options,
            ),
        )
