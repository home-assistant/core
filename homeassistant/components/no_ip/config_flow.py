"""Config flow for the No-IP.com integration."""

import logging
from typing import Any, override

from aiohttp import ClientError
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_DOMAIN, CONF_PASSWORD, CONF_TIMEOUT, CONF_USERNAME
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DEFAULT_TIMEOUT, DOMAIN
from .helpers import NoIpAuthError, NoIpError, NoIpHostError, update_no_ip

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_DOMAIN): cv.string,
        probatio.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(autocomplete="username")
        ),
        probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


class NoIpConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for No-IP.com."""

    async def _async_validate(self, data: dict[str, Any]) -> str | None:
        """Update the hostname and return the error key if that fails."""
        try:
            await update_no_ip(
                async_get_clientsession(self.hass),
                data[CONF_DOMAIN],
                data[CONF_USERNAME],
                data[CONF_PASSWORD],
                data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT),
            )
        except NoIpAuthError:
            return "invalid_auth"
        except NoIpHostError:
            return "host_not_found"
        except NoIpError:
            return "update_failed"
        except ClientError, TimeoutError:
            return "cannot_connect"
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
            self._async_abort_entries_match({CONF_DOMAIN: user_input[CONF_DOMAIN]})
            if error := await self._async_validate(user_input):
                errors["base"] = error
            else:
                # Another flow may have added the hostname during the validation
                self._async_abort_entries_match({CONF_DOMAIN: user_input[CONF_DOMAIN]})
                return self.async_create_entry(
                    title=user_input[CONF_DOMAIN], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                data_schema=STEP_USER_DATA_SCHEMA, suggested_values=user_input
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the configuration from YAML."""
        self._async_abort_entries_match({CONF_DOMAIN: import_data[CONF_DOMAIN]})
        if error := await self._async_validate(import_data):
            return self.async_abort(reason=error)

        # Another flow may have added the hostname during the validation
        self._async_abort_entries_match({CONF_DOMAIN: import_data[CONF_DOMAIN]})
        return self.async_create_entry(title=import_data[CONF_DOMAIN], data=import_data)
