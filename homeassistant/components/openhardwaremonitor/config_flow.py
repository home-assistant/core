"""Config flow for Open Hardware Monitor."""

import logging
from typing import Any, override

import probatio
from pyopenhwmon import (
    OHMClient,
    OHMDataError,
    OHMError,
    OHMNotFoundError,
    OHMTimeoutError,
)

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ENTITY_NAMESPACE, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DEFAULT_PORT, DOMAIN, REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)

# Connection, timeout and data failures can clear up on a later setup attempt.
_RETRYABLE_IMPORT_ERRORS = {"cannot_connect", "invalid_data", "timeout_connect"}


async def _async_validate(hass: HomeAssistant, host: str, port: int) -> dict[str, str]:
    """Validate the host and port by fetching data once."""
    if not host:
        return {"base": "invalid_host"}
    try:
        client = OHMClient(
            host,
            port=port,
            session=async_get_clientsession(hass),
            timeout=REQUEST_TIMEOUT,
        )
        await client.get_data()
    except OHMTimeoutError:
        return {"base": "timeout_connect"}
    except OHMDataError:
        return {"base": "invalid_data"}
    except OHMNotFoundError:
        return {"base": "not_an_ohm_server"}
    except OHMError as err:
        if err.transient:
            return {"base": "cannot_connect"}
        # The server responded, so the host is valid but not an OHM server
        return {"base": "not_an_ohm_server"}
    except Exception:
        _LOGGER.exception("Unexpected error validating %s:%s", host, port)
        return {"base": "unknown"}
    return {}


class OpenHardwareMonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Open Hardware Monitor."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = user_input[CONF_HOST]
            port: int = user_input[CONF_PORT]
            await self.async_set_unique_id(f"{host}:{port}")
            self._abort_if_unique_id_configured()
            if not (errors := await _async_validate(self.hass, host, port)):
                # A concurrent flow may have created the entry during validation
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=host, data={CONF_HOST: host, CONF_PORT: port}
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, user_input or {CONF_HOST: "", CONF_PORT: DEFAULT_PORT}
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle import of configuration from YAML."""
        host: str = import_data[CONF_HOST]
        port: int = import_data[CONF_PORT]

        await self.async_set_unique_id(f"{host}:{port}")
        self._abort_if_unique_id_configured()

        errors = await _async_validate(self.hass, host, port)
        if errors and (reason := errors["base"]) not in _RETRYABLE_IMPORT_ERRORS:
            return self.async_abort(reason=reason)

        # A concurrent import may have created the entry during validation
        self._abort_if_unique_id_configured()

        data = {CONF_HOST: host, CONF_PORT: port}
        if namespace := import_data.get(CONF_ENTITY_NAMESPACE):
            data[CONF_ENTITY_NAMESPACE] = namespace
        return self.async_create_entry(title=host, data=data)
