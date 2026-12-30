"""Config flow for flume integration."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from pyflumeng import AsyncFlumeClient, FlumeAuthError

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN, LOGGER
from .util import FLUME_ERRORS, create_auth

# If flume ever implements a login page for oauth
# we can use the oauth2 support built into Home Assistant.
#
# Currently they only implement the token endpoint
#
DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Required(CONF_CLIENT_ID): str,
        probatio.Required(probatio.Secret(CONF_CLIENT_SECRET)): str,
    }
)


async def _async_validate_input(
    hass: HomeAssistant, data: dict[str, Any]
) -> dict[str, str]:
    """Validate the supplied credentials without using a cached login."""
    if any(char in data[CONF_USERNAME] for char in ("/", "\\", "\0")):
        return {CONF_USERNAME: "invalid_username"}
    try:
        auth = create_auth(hass, data)
        devices = await AsyncFlumeClient(auth).list_devices()
    except FlumeAuthError:
        return {CONF_PASSWORD: "invalid_auth"}
    except FLUME_ERRORS:
        return {"base": "cannot_connect"}
    except Exception:  # noqa: BLE001
        LOGGER.exception("Unexpected error validating Flume credentials")
        return {"base": "unknown"}
    if not devices:
        return {"base": "cannot_connect"}
    data[CONF_TOKEN] = auth.token
    return {}


class FlumeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for flume."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Init flume config flow."""
        self._reauth_unique_id: str | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_USERNAME])
            self._abort_if_unique_id_configured()

            errors = await _async_validate_input(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_USERNAME], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "api_url": "https://portal.flumetech.com/settings#token"
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauth."""
        self._reauth_unique_id = self.context["unique_id"]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reauth input."""
        errors: dict[str, str] = {}
        existing_entry = await self.async_set_unique_id(self._reauth_unique_id)
        assert existing_entry
        if user_input is not None:
            new_data = {**existing_entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            errors = await _async_validate_input(self.hass, new_data)
            if not errors:
                self.hass.config_entries.async_update_entry(
                    existing_entry, data=new_data
                )
                await self.hass.config_entries.async_reload(existing_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            description_placeholders={"username": existing_entry.data[CONF_USERNAME]},
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                }
            ),
            errors=errors,
        )
