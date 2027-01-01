"""Config flow for the London Air integration."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from pylondonair import LondonAirClient, LondonAirConnectionError

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    AUTHORITIES,
    CONF_LOCATIONS,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    INTEGRATION_TITLE,
)

SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCATIONS): SelectSelector(
            SelectSelectorConfig(
                options=AUTHORITIES,
                multiple=True,
                mode=SelectSelectorMode.DROPDOWN,
                sort=True,
            )
        )
    }
)


class LondonAirConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a London Air config flow."""

    VERSION = CONFIG_ENTRY_VERSION

    async def _async_test_connection(self) -> None:
        """Verify the API is reachable, raising on failure."""
        client = LondonAirClient(session=async_get_clientsession(self.hass))
        await client.async_test_connection()

    def _remove_dropped_location_devices(
        self,
        entry_id: str,
        old_locations: list[str],
        new_locations: list[str],
    ) -> None:
        """Remove devices for locations no longer tracked."""
        removed = set(old_locations) - set(new_locations)
        if not removed:
            return
        device_registry = dr.async_get(self.hass)
        for location in removed:
            device = device_registry.async_get_device_by_identifier(
                (DOMAIN, location), entry_id
            )
            if device is not None:
                device_registry.async_remove_device(device.id)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial user step."""
        errors: dict[str, str] = {}
        if user_input is None:
            try:
                await self._async_test_connection()
            except LondonAirConnectionError:
                return self.async_abort(reason="cannot_connect")
        elif not user_input[CONF_LOCATIONS]:
            errors[CONF_LOCATIONS] = "required"
        else:
            return self.async_create_entry(
                title=INTEGRATION_TITLE,
                data={},
                options={CONF_LOCATIONS: user_input[CONF_LOCATIONS]},
            )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                SCHEMA,
                {
                    CONF_LOCATIONS: (
                        user_input[CONF_LOCATIONS]
                        if user_input is not None
                        else AUTHORITIES
                    )
                },
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a reconfiguration flow to change the tracked locations."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            if not user_input[CONF_LOCATIONS]:
                errors[CONF_LOCATIONS] = "required"
            else:
                self._remove_dropped_location_devices(
                    entry.entry_id,
                    entry.options[CONF_LOCATIONS],
                    user_input[CONF_LOCATIONS],
                )
                return self.async_update_reload_and_abort(
                    entry,
                    options={CONF_LOCATIONS: user_input[CONF_LOCATIONS]},
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                SCHEMA,
                {CONF_LOCATIONS: entry.options[CONF_LOCATIONS]},
            ),
            errors=errors,
        )

    async def async_step_import(
        self, import_config: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle import from configuration.yaml."""
        try:
            await self._async_test_connection()
        except LondonAirConnectionError:
            return self.async_abort(reason="cannot_connect")
        return self.async_create_entry(
            title=INTEGRATION_TITLE,
            data={},
            options={CONF_LOCATIONS: list(import_config[CONF_LOCATIONS])},
        )
