"""Configure an IamMeter device."""

from typing import Any, override

from iammeter.client import Client
import probatio

from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import async_read_meter
from .const import DEFAULT_PORT, DOMAIN

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)


class IammeterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a meter by its serial number."""

    async def _async_create_meter_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Check the connection before creating the entry."""
        client = await self.hass.async_add_executor_job(
            Client, data[CONF_HOST], data[CONF_PORT]
        )
        meter = await async_read_meter(self.hass, client)
        entry = await self.async_set_unique_id(meter["sn"])
        endpoint = {CONF_HOST: data[CONF_HOST], CONF_PORT: data[CONF_PORT]}
        updates = None
        if (
            self.source == SOURCE_IMPORT
            and entry
            and any(entry.data.get(key) != value for key, value in endpoint.items())
        ):
            if entry.source != SOURCE_IMPORT:
                return self.async_abort(reason="yaml_address_mismatch")
            if entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
                return self.async_abort(
                    reason="already_in_progress",
                    translation_domain=HOMEASSISTANT_DOMAIN,
                )
            updates = endpoint
        self._abort_if_unique_id_configured(updates=updates)
        return self.async_create_entry(
            title=data.get(CONF_NAME, f"IamMeter {meter['sn']}"),
            data=endpoint,
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle setup from the user interface."""
        errors = {}
        if user_input is not None:
            try:
                return await self._async_create_meter_entry(user_input)
            except UpdateFailed, ValueError:
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(DATA_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a configured YAML sensor."""
        try:
            return await self._async_create_meter_entry(import_data)
        except UpdateFailed, ValueError:
            return self.async_abort(reason="cannot_connect")
