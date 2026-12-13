"""Config flow for Google Wifi integration."""

from typing import Any, override

from googlewifiapi import GoogleWifiAPI
from googlewifiapi.exception import (
    GoogleWifiConnectionError,
    GoogleWifiDataValidationError,
    GoogleWifiException,
    GoogleWifiHttpError,
    GoogleWifiInvalidHostError,
    GoogleWifiResponseError,
    GoogleWifiTimeoutError,
)
import probatio

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_ENTITY_NAMESPACE, CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DEFAULT_HOST, DEFAULT_NAME, DOMAIN, LOGGER

USER_SCHEMA = probatio.Schema({probatio.Required(CONF_HOST): str})

# Connection and timeout failures can clear up on a later setup attempt.
_RETRYABLE_IMPORT_ERRORS = {"cannot_connect", "timeout_connect"}


async def _validate_host(hass: HomeAssistant, host: str) -> dict[str, str]:
    """Validate the host."""
    try:
        await GoogleWifiAPI(host, sess=async_get_clientsession(hass)).async_update()
    except GoogleWifiInvalidHostError:
        return {CONF_HOST: "invalid_host"}
    except GoogleWifiTimeoutError:
        return {"base": "timeout_connect"}
    except GoogleWifiResponseError, GoogleWifiDataValidationError:
        return {"base": "invalid_response"}
    except GoogleWifiConnectionError, GoogleWifiHttpError:
        return {"base": "cannot_connect"}
    except GoogleWifiException:
        LOGGER.exception(
            "Unexpected error communicating with the Google Wifi router at %s",
            host,
        )
        return {"base": "unknown"}
    return {}


class GoogleWifiConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Google Wifi."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = user_input[CONF_HOST]
            self._async_abort_entries_match({CONF_HOST: host})
            if not (errors := await _validate_host(self.hass, host)):
                # Another flow may have added this host during validation
                self._async_abort_entries_match({CONF_HOST: host})
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, user_input or {CONF_HOST: DEFAULT_HOST}
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the reconfigure step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = user_input[CONF_HOST]
            self._async_abort_entries_match({CONF_HOST: host})
            if not (errors := await _validate_host(self.hass, host)):
                # Another flow may have added this host during validation
                self._async_abort_entries_match({CONF_HOST: host})
                return self.async_update_reload_and_abort(
                    self._get_reconfigure_entry(),
                    data_updates=user_input,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, user_input or self._get_reconfigure_entry().data
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle import of configuration from YAML."""
        host: str = import_data[CONF_HOST]
        name: str = import_data[CONF_NAME]

        self._async_abort_entries_match({CONF_HOST: host})
        errors = await _validate_host(self.hass, host)
        if (
            errors
            and (reason := next(iter(errors.values()))) not in _RETRYABLE_IMPORT_ERRORS
        ):
            return self.async_abort(reason=reason)
        # YAML platforms are set up concurrently
        self._async_abort_entries_match({CONF_HOST: host})

        data: dict[str, str] = {CONF_HOST: host}
        if namespace := import_data.get(CONF_ENTITY_NAMESPACE):
            data[CONF_ENTITY_NAMESPACE] = namespace

        return self.async_create_entry(title=name, data=data)
