"""Config flow to configure the GeoNet NZ Volcano integration."""

from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_UNIT_SYSTEM,
)
from homeassistant.helpers.selector import LocationSelector, LocationSelectorConfig
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .const import DEFAULT_RADIUS, DOMAIN, IMPERIAL_UNITS, METRIC_UNITS

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        ),
    }
)


class GeonetnzVolcanoFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a GeoNet NZ Volcano config flow."""

    VERSION = 2

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a config entry from configuration.yaml."""
        self._async_abort_entries_match(
            {
                CONF_LATITUDE: import_data[CONF_LOCATION][CONF_LATITUDE],
                CONF_LONGITUDE: import_data[CONF_LOCATION][CONF_LONGITUDE],
            }
        )
        return await self.async_step_user(import_data)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the start of the config flow."""
        errors: dict[str, str] = {}

        if not user_input:
            return self.async_show_form(
                step_id="user",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_USER_DATA_SCHEMA,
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
        user_input[CONF_LOCATION].setdefault(CONF_RADIUS, DEFAULT_RADIUS)

        identifier = (
            f"{user_input[CONF_LOCATION][CONF_LATITUDE]}, "
            f"{user_input[CONF_LOCATION][CONF_LONGITUDE]}"
        )

        self._async_abort_entries_match(
            {
                CONF_LATITUDE: user_input[CONF_LOCATION][CONF_LATITUDE],
                CONF_LONGITUDE: user_input[CONF_LOCATION][CONF_LONGITUDE],
            }
        )
        await self.async_set_unique_id(identifier)
        self._abort_if_unique_id_configured()

        if self.hass.config.units is US_CUSTOMARY_SYSTEM:
            user_input[CONF_UNIT_SYSTEM] = IMPERIAL_UNITS
        else:
            user_input[CONF_UNIT_SYSTEM] = METRIC_UNITS

        return self.async_create_entry(title=identifier, data=user_input)
