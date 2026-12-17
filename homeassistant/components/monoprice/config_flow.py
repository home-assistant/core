"""Config flow for Monoprice 6-Zone Amplifier integration."""

import asyncio
import logging
from typing import Any, override

import probatio
from pymonoprice import get_monoprice
from serialx import SerialException

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import SerialPortSelector
from homeassistant.helpers.typing import VolDictType

from . import MonopriceConfigEntry, cleanup
from .const import (
    CONF_SOURCE_1,
    CONF_SOURCE_2,
    CONF_SOURCE_3,
    CONF_SOURCE_4,
    CONF_SOURCE_5,
    CONF_SOURCE_6,
    CONF_SOURCES,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

SOURCES = [
    CONF_SOURCE_1,
    CONF_SOURCE_2,
    CONF_SOURCE_3,
    CONF_SOURCE_4,
    CONF_SOURCE_5,
    CONF_SOURCE_6,
]

OPTIONS_FOR_DATA: VolDictType = {probatio.Optional(source): str for source in SOURCES}

DATA_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_PORT): SerialPortSelector(), **OPTIONS_FOR_DATA}
)

RECONFIGURE_DATA_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_PORT): SerialPortSelector()}
)


@callback
def _sources_from_config(data):
    sources_config = {
        str(idx + 1): data.get(source) for idx, source in enumerate(SOURCES)
    }

    return {
        index: name.strip()
        for index, name in sources_config.items()
        if (name is not None and name.strip() != "")
    }


async def validate_input(hass: HomeAssistant, data):
    """Validate the user input allows us to connect.

    Data has the keys from DATA_SCHEMA with values provided by the user.
    """
    try:
        await hass.async_add_executor_job(get_monoprice, data[CONF_PORT])
    except SerialException as err:
        _LOGGER.error("Error connecting to Monoprice controller")
        raise CannotConnect from err

    sources = _sources_from_config(data)

    # Return info that you want to store in the config entry.
    return {CONF_PORT: data[CONF_PORT], CONF_SOURCES: sources}


def _probe_port(port: str) -> None:
    """Open and release a connection to validate the port.

    Done entirely in the executor so opening and releasing the serial
    connection never blocks the event loop.
    """
    cleanup(get_monoprice(port))


class MonoPriceConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Monoprice 6-Zone Amplifier."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors = {}
        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(title=user_input[CONF_PORT], data=info)

        return self.async_show_form(
            step_id="user", data_schema=DATA_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the serial port."""
        step = self._async_reconfigure(user_input)
        if user_input is None:
            return await step

        # Finish unloading, probing, and setting up even if the client disconnects.
        task = self.hass.async_create_task(step, f"{DOMAIN} reconfigure {self.flow_id}")
        return await asyncio.shield(task)

    async def _async_reconfigure(
        self, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            port = user_input[CONF_PORT]

            # A non-recoverable state (e.g. a previous failed unload) makes
            # async_unload() raise instead of returning False.
            if not reconfigure_entry.state.recoverable:
                return self.async_abort(reason="reconfigure_unload_failed")

            # The entry may already hold this exact port open, so free it
            # before probing, whether or not the port is actually changing.
            if not await self.hass.config_entries.async_unload(
                reconfigure_entry.entry_id
            ):
                return self.async_abort(reason="reconfigure_unload_failed")

            try:
                await self.hass.async_add_executor_job(_probe_port, port)
            except SerialException:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Keep the title in sync with the port, unless it was
                # customized to something other than the previous port.
                title = (
                    port
                    if reconfigure_entry.title == reconfigure_entry.data[CONF_PORT]
                    else reconfigure_entry.title
                )
                self.hass.config_entries.async_update_entry(
                    reconfigure_entry,
                    title=title,
                    data={**reconfigure_entry.data, CONF_PORT: port},
                )

            await self.hass.config_entries.async_setup(reconfigure_entry.entry_id)

            if not errors:
                return self.async_abort(
                    reason="reconfigure_successful",
                    translation_domain=HOMEASSISTANT_DOMAIN,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_DATA_SCHEMA, reconfigure_entry.data
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: MonopriceConfigEntry,
    ) -> MonopriceOptionsFlowHandler:
        """Define the config flow to handle options."""
        return MonopriceOptionsFlowHandler()


@callback
def _key_for_source(index, source, previous_sources):
    if str(index) in previous_sources:
        key = probatio.Optional(
            source, description={"suggested_value": previous_sources[str(index)]}
        )
    else:
        key = probatio.Optional(source)

    return key


class MonopriceOptionsFlowHandler(OptionsFlow):
    """Handle a Monoprice options flow."""

    @callback
    def _previous_sources(self):
        if CONF_SOURCES in self.config_entry.options:
            previous = self.config_entry.options[CONF_SOURCES]
        else:
            previous = self.config_entry.data[CONF_SOURCES]

        return previous

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(
                title="", data={CONF_SOURCES: _sources_from_config(user_input)}
            )

        previous_sources = self._previous_sources()

        options = {
            _key_for_source(idx + 1, source, previous_sources): str
            for idx, source in enumerate(SOURCES)
        }

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(options),
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""
