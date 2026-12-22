"""Config flow for Open Hardware Monitor."""

import logging
from typing import Any, override

import probatio
from pyopenhwmon import (
    OHMClient,
    OHMData,
    OHMDataError,
    OHMError,
    OHMNotFoundError,
    OHMTimeoutError,
)

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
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


async def _async_validate(
    hass: HomeAssistant, host: str, port: int
) -> OHMData | dict[str, str]:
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
        data = await client.get_data()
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
    if not data.computers:
        return {"base": "invalid_data"}
    return data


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
            result = await _async_validate(self.hass, host, port)
            if not isinstance(result, dict):
                name = result.computers[0].name
                await self.async_set_unique_id(name)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=name, data={CONF_HOST: host, CONF_PORT: port}
                )
            errors = result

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

        result = await _async_validate(self.hass, host, port)
        if isinstance(result, dict):
            return self.async_abort(reason=result["base"])
        name = result.computers[0].name
        await self.async_set_unique_id(name)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=name, data={CONF_HOST: host, CONF_PORT: port}
        )
