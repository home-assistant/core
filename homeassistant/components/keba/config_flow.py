"""Config flow for the KEBA charging station integration."""

import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST

from . import KebaHandler
from .const import (
    CONF_FS,
    CONF_FS_FALLBACK,
    CONF_FS_INTERVAL,
    CONF_FS_PERSIST,
    CONF_FS_TIMEOUT,
    CONF_RFID,
    DEFAULT_FS_INTERVAL,
    DEFAULT_RFID,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema({probatio.Required(CONF_HOST): str})

OPTION_KEYS = (
    CONF_RFID,
    CONF_FS,
    CONF_FS_TIMEOUT,
    CONF_FS_FALLBACK,
    CONF_FS_PERSIST,
    CONF_FS_INTERVAL,
)


class KebaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a KEBA charging station."""

    VERSION = 1

    async def _async_get_station(self, host: str) -> tuple[str, str]:
        """Return the serial number and the name of the station at the host.

        Raises OSError if the station does not answer.
        """
        keba = KebaHandler(self.hass, host, DEFAULT_RFID, DEFAULT_FS_INTERVAL)
        try:
            if not await keba.setup() or keba.serial is None:
                raise ConnectionError(f"No serial number from {host}")
            return keba.serial, keba.device_name
        finally:
            # Release UDP port 7090, which setting up the entry binds again.
            keba.close()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host: str = user_input[CONF_HOST]
            try:
                serial, name = await self._async_get_station(host)
            except OSError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(serial)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=name, data={CONF_HOST: host})

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the YAML configuration."""
        host: str = import_data[CONF_HOST]
        try:
            serial, name = await self._async_get_station(host)
        except OSError:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        await self.async_set_unique_id(serial)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=name,
            data={CONF_HOST: host},
            options={
                key: import_data[key] for key in OPTION_KEYS if key in import_data
            },
        )
