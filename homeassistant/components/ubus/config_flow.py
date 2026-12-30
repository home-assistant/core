"""Config flow for the OpenWrt (ubus) integration."""

from typing import Any, override

from aioubus import Capabilities, PresenceSource, UbusAuthenticationError, UbusError
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from .const import CONF_SCOPE, DEFAULT_SSL, DEFAULT_VERIFY_SSL, DOMAIN, Scope
from .coordinator import async_create_client, get_scope_error

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Optional(CONF_SSL, default=DEFAULT_SSL): bool,
        probatio.Optional(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
    }
)


class UbusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenWrt (ubus)."""

    VERSION = 2
    MINOR_VERSION = 2

    _capabilities: Capabilities
    _data: dict[str, Any]

    async def _async_check_capabilities(self, data: dict[str, Any]) -> dict[str, str]:
        """Log in and store what the account can read; return the form errors."""
        try:
            self._capabilities = await async_create_client(
                self.hass, data
            ).check_capabilities()
        except UbusAuthenticationError:
            return {"base": "invalid_auth"}
        except UbusError, ValueError:
            return {"base": "cannot_connect"}
        return {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})
            errors = await self._async_check_capabilities(user_input)
            if not errors:
                self._data = user_input
                return await self.async_step_scope()

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_scope(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose which clients to track."""
        errors: dict[str, str] = {}
        if user_input is not None:
            scope = Scope(user_input[CONF_SCOPE])
            self._data = {**self._data, CONF_SCOPE: scope}
            # Checked again, as the user may have changed the router's setup.
            errors = await self._async_check_capabilities(self._data)
            if not errors:
                if error := get_scope_error(self._capabilities, scope):
                    errors["base"] = error
                elif (
                    scope is Scope.LAN
                    and not self._capabilities.sources[PresenceSource.ARP].usable
                ):
                    return await self.async_step_no_arp_scan()
                else:
                    return self._async_create_entry()
        else:
            scope = (
                Scope.WIFI
                if get_scope_error(self._capabilities, Scope.LAN)
                else Scope.LAN
            )

        return self.async_show_form(
            step_id="scope",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_SCOPE, default=scope): SelectSelector(
                        SelectSelectorConfig(
                            options=list(Scope), translation_key="scope"
                        )
                    )
                }
            ),
            description_placeholders={"host": self._data[CONF_HOST]},
            errors=errors,
        )

    async def async_step_no_arp_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm tracking the LAN without arp-scan, which misses idle clients."""
        if user_input is not None:
            return self._async_create_entry()
        return self.async_show_form(
            step_id="no_arp_scan",
            description_placeholders={"host": self._data[CONF_HOST]},
        )

    @callback
    def _async_create_entry(self) -> ConfigFlowResult:
        # Another flow may have added the host since the user step.
        self._async_abort_entries_match({CONF_HOST: self._data[CONF_HOST]})
        return self.async_create_entry(title=self._data[CONF_HOST], data=self._data)

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a configuration from configuration.yaml."""
        self._async_abort_entries_match({CONF_HOST: import_data[CONF_HOST]})

        try:
            await async_create_client(self.hass, import_data).login()
        except UbusAuthenticationError:
            return self.async_abort(reason="invalid_auth")
        except UbusError, ValueError:
            return self.async_abort(reason="cannot_connect")

        return self.async_create_entry(
            title=import_data[CONF_HOST], data={**import_data, CONF_SCOPE: Scope.WIFI}
        )
