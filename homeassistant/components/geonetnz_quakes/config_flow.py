"""Config flow to configure the GeoNet NZ Quakes integration."""

import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
)
from homeassistant.helpers.selector import LocationSelector, LocationSelectorConfig

from .const import (
    CONF_MINIMUM_MAGNITUDE,
    CONF_MMI,
    DEFAULT_MINIMUM_MAGNITUDE,
    DEFAULT_MMI,
    DEFAULT_RADIUS,
    DOMAIN,
)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        ),
        probatio.Optional(CONF_MMI, default=DEFAULT_MMI): probatio.All(
            probatio.Coerce(int), probatio.Range(min=-1, max=8)
        ),
    }
)

_LOGGER = logging.getLogger(__name__)


class GeonetnzQuakesFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a GeoNet NZ Quakes config flow."""

    VERSION = 2

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a config entry from configuration.yaml."""
        return await self.async_step_user(import_data)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the start of the config flow."""
        errors: dict[str, str] = {}

        _LOGGER.debug("User input: %s", user_input)
        if not user_input:
            return self.async_show_form(
                step_id="user",
                data_schema=self.add_suggested_values_to_schema(
                    DATA_SCHEMA,
                    user_input
                    or {
                        CONF_LOCATION: {
                            CONF_LATITUDE: self.hass.config.latitude,
                            CONF_LONGITUDE: self.hass.config.longitude,
                            CONF_RADIUS: DEFAULT_RADIUS,
                        }
                    },
                ),
                errors=errors,
            )

        identifier = (
            f"{user_input[CONF_LOCATION][CONF_LATITUDE]},"
            f" {user_input[CONF_LOCATION][CONF_LONGITUDE]}"
        )

        await self.async_set_unique_id(identifier)
        self._abort_if_unique_id_configured()

        user_input.setdefault(CONF_MINIMUM_MAGNITUDE, DEFAULT_MINIMUM_MAGNITUDE)
        user_input[CONF_LOCATION].setdefault(CONF_RADIUS, DEFAULT_RADIUS)

        return self.async_create_entry(title=identifier, data=user_input)
