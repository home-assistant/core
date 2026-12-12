"""Config flow for the KEBA charging station integration."""

import logging
import string
from typing import Any, override

import probatio

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, UnitOfElectricCurrent, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import KebaConfigEntry, KebaHandler
from .const import (
    CONF_FS,
    CONF_FS_FALLBACK,
    CONF_FS_INTERVAL,
    CONF_FS_PERSIST,
    CONF_FS_TIMEOUT,
    CONF_RFID,
    DEFAULT_FS,
    DEFAULT_FS_FALLBACK,
    DEFAULT_FS_INTERVAL,
    DEFAULT_FS_PERSIST,
    DEFAULT_FS_TIMEOUT,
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


DEFAULT_OPTIONS: dict[str, Any] = {
    CONF_RFID: DEFAULT_RFID,
    CONF_FS: DEFAULT_FS,
    CONF_FS_TIMEOUT: DEFAULT_FS_TIMEOUT,
    CONF_FS_FALLBACK: DEFAULT_FS_FALLBACK,
    CONF_FS_PERSIST: DEFAULT_FS_PERSIST,
    CONF_FS_INTERVAL: DEFAULT_FS_INTERVAL,
}

# The ranges are the ones keba-kecontact checks before sending a command.
OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_RFID): selector.TextSelector(),
        probatio.Required(CONF_FS_INTERVAL): probatio.All(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=600,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement=UnitOfTime.SECONDS,
                )
            ),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_FS): selector.BooleanSelector(),
        probatio.Required(CONF_FS_TIMEOUT): probatio.All(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=10,
                    max=600,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement=UnitOfTime.SECONDS,
                )
            ),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_FS_FALLBACK): probatio.All(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=63,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement=UnitOfElectricCurrent.AMPERE,
                )
            ),
            probatio.Coerce(int),
        ),
        # Stored as 0 or 1, as the YAML configuration had it.
        probatio.Required(CONF_FS_PERSIST): probatio.All(
            selector.BooleanSelector(), probatio.Coerce(int)
        ),
    }
)


class KebaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a KEBA charging station."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: KebaConfigEntry) -> KebaOptionsFlow:
        """Create the options flow."""
        return KebaOptionsFlow()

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


class KebaOptionsFlow(OptionsFlowWithReload):
    """Handle the options of a KEBA charging station."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            rfid: str = user_input[CONF_RFID].strip()
            if not 0 < len(rfid) <= 16 or any(
                char not in string.hexdigits for char in rfid
            ):
                errors[CONF_RFID] = "invalid_rfid"
            if 0 < user_input[CONF_FS_FALLBACK] < 6:
                errors[CONF_FS_FALLBACK] = "invalid_fallback"
            if not errors:
                return self.async_create_entry(data={**user_input, CONF_RFID: rfid})

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA,
                user_input or {**DEFAULT_OPTIONS, **self.config_entry.options},
            ),
            errors=errors,
        )
