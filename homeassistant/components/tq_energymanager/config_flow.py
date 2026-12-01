"""Config flow for tq_energymanager integration."""

from collections.abc import Mapping
import logging
from typing import Any, override
from urllib.parse import urlparse

import probatio
import requests
from tqenergymanager300.tqenergymanager300 import TqEnergyManagerJsonClient

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service_info.ssdp import ATTR_UPNP_SERIAL, SsdpServiceInfo

from .const import CONF_SERIALNUMBER, DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_SERIALNUMBER): str,
        probatio.Required(CONF_PASSWORD): str,
    }
)

STEP_REAUTH_DATA_SCHEMA = probatio.Schema({probatio.Required(CONF_PASSWORD): str})


async def validate_input(hass: HomeAssistant, data: Mapping[str, Any]) -> None:
    """Validate the user input allows us to connect.

    Raises CannotConnect or InvalidAuth.
    """
    client = TqEnergyManagerJsonClient(
        data[CONF_HOST], data[CONF_SERIALNUMBER], data[CONF_PASSWORD]
    )

    try:
        # The library is not async, so run it in the executor
        logged_in = await hass.async_add_executor_job(client.login)
    except requests.exceptions.RequestException as exc:
        raise CannotConnect from exc
    if not logged_in:
        raise InvalidAuth


class TqEnergyManagerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for tq_energymanager."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._ssdp_info: dict[str, str] = {}

    async def _async_validate(self, data: Mapping[str, Any]) -> str | None:
        """Validate the data and return an error key, or None if it is valid."""
        try:
            await validate_input(self.hass, data)
        except CannotConnect:
            return "cannot_connect"
        except InvalidAuth:
            return "invalid_auth"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return "unknown"
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_SERIALNUMBER])
            self._abort_if_unique_id_configured()

            if error := await self._async_validate(user_input):
                errors["base"] = error
            else:
                return self.async_create_entry(
                    title="Energy Manager 300", data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    @override
    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> ConfigFlowResult:
        """Handle the SSDP discovery step."""
        _LOGGER.debug("async_step_ssdp: discovery_info: %s", discovery_info)

        host = urlparse(discovery_info.ssdp_location).hostname
        serial_number = discovery_info.upnp.get(ATTR_UPNP_SERIAL)
        if host is None or serial_number is None:
            return self.async_abort(reason="cannot_connect")

        await self.async_set_unique_id(serial_number)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        # Remember for next step
        self._ssdp_info = {
            CONF_HOST: str(host),
            CONF_SERIALNUMBER: str(serial_number),
        }

        return await self.async_step_ssdp_user()

    async def async_step_ssdp_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reduced configuration step after SSDP."""
        errors: dict[str, str] = {}

        if user_input is not None:
            config_data = {
                **user_input,
                CONF_SERIALNUMBER: self._ssdp_info[CONF_SERIALNUMBER],
            }
            if error := await self._async_validate(config_data):
                errors["base"] = error
            else:
                return self.async_create_entry(
                    title="Energy Manager 300", data=config_data
                )

        return self.async_show_form(
            step_id="ssdp_user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_HOST, default=self._ssdp_info[CONF_HOST]
                    ): str,
                    probatio.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication when the credentials are no longer valid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()

        if user_input is not None:
            new_data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            if error := await self._async_validate(new_data):
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(entry, data=new_data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""
