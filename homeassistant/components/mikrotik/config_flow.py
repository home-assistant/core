"""Config flow for Mikrotik."""

from collections.abc import Mapping
from pathlib import Path
import ssl
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ARP_PING,
    CONF_DETECTION_TIME,
    CONF_FORCE_DHCP,
    CONF_SSL_CA,
    DEFAULT_API_PORT,
    DEFAULT_DETECTION_TIME,
    DEFAULT_NAME,
    DOMAIN,
)
from .coordinator import MikrotikConfigEntry, get_api
from .errors import CannotConnect, InvalidCA, InvalidCertificate, LoginError

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(autocomplete="username")
        ),
        probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
        probatio.Optional(CONF_PORT, default=DEFAULT_API_PORT): int,
        probatio.Optional(CONF_VERIFY_SSL, default=False): bool,
        probatio.Optional(CONF_SSL_CA, default=""): TextSelector(),
    }
)


def _load_ca_bundle(ca_file: str) -> None:
    """Load a CA bundle, raising if it is missing or invalid."""
    ssl.create_default_context(cafile=ca_file)


class MikrotikFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a Mikrotik config flow."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: MikrotikConfigEntry,
    ) -> MikrotikOptionsFlowHandler:
        """Get the options flow for this handler."""
        return MikrotikOptionsFlowHandler()

    async def _async_validate_ca(self, user_input: dict[str, Any]) -> dict[str, str]:
        """Validate the optional CA bundle and drop an empty value."""
        if not (ca_file := user_input.get(CONF_SSL_CA)):
            user_input.pop(CONF_SSL_CA, None)
            return {}
        if not user_input.get(CONF_VERIFY_SSL):
            return {CONF_SSL_CA: "ssl_ca_requires_ssl"}
        resolved = (
            ca_file if Path(ca_file).is_absolute() else self.hass.config.path(ca_file)
        )
        try:
            await self.hass.async_add_executor_job(_load_ca_bundle, resolved)
        except OSError:
            return {CONF_SSL_CA: "invalid_ca"}
        return {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        errors = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})

            errors.update(await self._async_validate_ca(user_input))

            if not errors:
                try:
                    await self.hass.async_add_executor_job(
                        get_api, user_input, self.hass.config.config_dir
                    )
                except InvalidCA:
                    errors[CONF_SSL_CA] = "invalid_ca"
                except InvalidCertificate:
                    errors["base"] = "invalid_certificate"
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except LoginError:
                    errors[CONF_USERNAME] = "invalid_auth"
                    errors[CONF_PASSWORD] = "invalid_auth"

            if not errors:
                return self.async_create_entry(
                    title=f"{DEFAULT_NAME} ({user_input[CONF_HOST]})", data=user_input
                )
        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the integration."""
        errors = {}
        reconfigure_entry = self._get_reconfigure_entry()
        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})

            errors.update(await self._async_validate_ca(user_input))

            if not errors:
                try:
                    await self.hass.async_add_executor_job(
                        get_api, user_input, self.hass.config.config_dir
                    )
                except InvalidCA:
                    errors[CONF_SSL_CA] = "invalid_ca"
                except InvalidCertificate:
                    errors["base"] = "invalid_certificate"
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except LoginError:
                    errors[CONF_USERNAME] = "invalid_auth"
                    errors[CONF_PASSWORD] = "invalid_auth"

            if not errors:
                data = {**reconfigure_entry.data, **user_input}
                if ca_file := user_input.get(CONF_SSL_CA):
                    data[CONF_SSL_CA] = ca_file
                else:
                    data.pop(CONF_SSL_CA, None)
                return self.async_update_reload_and_abort(reconfigure_entry, data=data)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA, reconfigure_entry.data
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauth dialog."""
        errors = {}

        reauth_entry = self._get_reauth_entry()
        if user_input is not None:
            user_input = {**reauth_entry.data, **user_input}
            try:
                await self.hass.async_add_executor_job(
                    get_api, user_input, self.hass.config.config_dir
                )
            except InvalidCA:
                errors["base"] = "invalid_ca"
            except InvalidCertificate:
                errors["base"] = "invalid_certificate"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except LoginError:
                errors[CONF_PASSWORD] = "invalid_auth"

            if not errors:
                return self.async_update_reload_and_abort(reauth_entry, data=user_input)

        return self.async_show_form(
            description_placeholders={"username": reauth_entry.data[CONF_USERNAME]},
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    ),
                }
            ),
            errors=errors,
        )


class MikrotikOptionsFlowHandler(OptionsFlow):
    """Handle Mikrotik options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the Mikrotik options."""
        return await self.async_step_device_tracker()

    async def async_step_device_tracker(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the device tracker options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = {
            probatio.Optional(
                CONF_FORCE_DHCP,
                default=self.config_entry.options.get(CONF_FORCE_DHCP, False),
            ): bool,
            probatio.Optional(
                CONF_ARP_PING,
                default=self.config_entry.options.get(CONF_ARP_PING, False),
            ): bool,
            probatio.Optional(
                CONF_DETECTION_TIME,
                default=self.config_entry.options.get(
                    CONF_DETECTION_TIME, DEFAULT_DETECTION_TIME
                ),
            ): int,
        }

        return self.async_show_form(
            step_id="device_tracker", data_schema=probatio.Schema(options)
        )
