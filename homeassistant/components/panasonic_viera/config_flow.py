"""Config flow for Panasonic Viera TV integration."""

from functools import partial
import logging
from typing import Any, override
from urllib.error import URLError

from panasonic_viera import TV_TYPE_ENCRYPTED, RemoteControl, SOAPError
import probatio

from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PIN, CONF_PORT
from homeassistant.core import callback

from . import PanasonicVieraConfigEntry
from .const import (
    ATTR_DEVICE_INFO,
    ATTR_FRIENDLY_NAME,
    ATTR_UDN,
    CONF_APP_ID,
    CONF_ENCRYPTION_KEY,
    CONF_INPUT_SOURCES,
    CONF_ON_ACTION,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DOMAIN,
    ERROR_INVALID_PIN_CODE,
    INPUT_KEYS,
)

_LOGGER = logging.getLogger(__name__)


def _create_remote_and_get_device_info(
    host: str, port: int
) -> tuple[RemoteControl, dict[str, Any]]:
    """Create the remote and fetch the device info."""
    remote = RemoteControl(host, port)
    return remote, remote.get_device_info()


class PanasonicVieraConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for Panasonic Viera."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: PanasonicVieraConfigEntry,
    ) -> PanasonicVieraOptionsFlow:
        """Configure input names for TVs without input discovery."""
        return PanasonicVieraOptionsFlow()

    def __init__(self) -> None:
        """Initialize the Panasonic Viera config flow."""
        self._data: dict[str, Any] = {
            CONF_HOST: None,
            CONF_PORT: None,
            CONF_ON_ACTION: None,
            ATTR_DEVICE_INFO: None,
        }

        self._remote: RemoteControl | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_load_data(user_input)
            try:
                remote, device_info = await self.hass.async_add_executor_job(
                    _create_remote_and_get_device_info,
                    self._data[CONF_HOST],
                    self._data[CONF_PORT],
                )
            except (URLError, SOAPError, OSError) as err:
                _LOGGER.error("Could not establish remote connection: %s", err)
                # The YAML configuration is imported again at the next start, while
                # a form left behind shows up as a discovery that cannot be ignored
                if self.source == SOURCE_IMPORT:
                    return self.async_abort(reason="cannot_connect")
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("An unknown error occurred")
                return self.async_abort(reason="unknown")
            else:
                self._remote = remote
                self._data[ATTR_DEVICE_INFO] = device_info
                await self.async_set_unique_id(device_info[ATTR_UDN])
                self._abort_if_unique_id_configured()

                if self._data[CONF_NAME] == DEFAULT_NAME:
                    self._data[CONF_NAME] = self._data[ATTR_DEVICE_INFO][
                        ATTR_FRIENDLY_NAME
                    ].replace("_", " ")

                if remote.type == TV_TYPE_ENCRYPTED:
                    return await self.async_step_pairing()

                return self.async_create_entry(
                    title=self._data[CONF_NAME],
                    data=self._data,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_HOST,
                        default=self._data[CONF_HOST]
                        if self._data[CONF_HOST] is not None
                        else "",
                    ): str,
                }
            ),
            errors=errors,
        )

    async def async_step_pairing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the pairing step."""
        errors: dict[str, str] = {}
        assert self._remote is not None

        if user_input is not None:
            pin = user_input[CONF_PIN]
            try:
                await self.hass.async_add_executor_job(
                    partial(self._remote.authorize_pin_code, pincode=pin)
                )
            except SOAPError as err:
                _LOGGER.error("Invalid PIN code: %s", err)
                errors["base"] = ERROR_INVALID_PIN_CODE
            except (URLError, OSError) as err:
                _LOGGER.error("The remote connection was lost: %s", err)
                return self.async_abort(reason="cannot_connect")
            except Exception:
                _LOGGER.exception("Unknown error")
                return self.async_abort(reason="unknown")

            if "base" not in errors:
                encryption_data = {
                    CONF_APP_ID: self._remote.app_id,
                    CONF_ENCRYPTION_KEY: self._remote.enc_key,
                }

                self._data = {**self._data, **encryption_data}

                return self.async_create_entry(
                    title=self._data[CONF_NAME],
                    data=self._data,
                )

        try:
            await self.hass.async_add_executor_job(
                partial(self._remote.request_pin_code, name="Home Assistant")
            )
        except (URLError, SOAPError, OSError) as err:
            _LOGGER.error("The remote connection was lost: %s", err)
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unknown error")
            return self.async_abort(reason="unknown")

        return self.async_show_form(
            step_id="pairing",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_PIN)): str}
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a config entry from configuration.yaml."""
        return await self.async_step_user(user_input=import_data)

    async def async_load_data(self, config: dict[str, Any]) -> None:
        """Load the data."""
        self._data = config

        self._data[CONF_NAME] = self._data.get(CONF_NAME, DEFAULT_NAME)
        self._data[CONF_PORT] = self._data.get(CONF_PORT, DEFAULT_PORT)
        self._data[CONF_ON_ACTION] = self._data.get(CONF_ON_ACTION)

        # The unique ID of an entry is the UDN of the TV, which is only known once
        # the TV has been reached, so look for an existing entry by host first
        self._async_abort_entries_match({CONF_HOST: self._data[CONF_HOST]})


class PanasonicVieraOptionsFlow(OptionsFlowWithReload):
    """Name the inputs that can be selected with remote keys."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Leave unused inputs blank."""
        errors: dict[str, str] = {}
        if user_input is not None:
            names = {
                port: name
                for port in INPUT_KEYS
                if (name := user_input.get(port.lower(), "").strip())
            }
            if len({name.casefold() for name in names.values()}) == len(names):
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_INPUT_SOURCES: {name: port for port, name in names.items()}
                    },
                )
            errors["base"] = "duplicate_name"

        configured = self.config_entry.options.get(CONF_INPUT_SOURCES, {})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {probatio.Optional(port.lower()): str for port in INPUT_KEYS}
                ),
                user_input
                if user_input is not None
                else {port.lower(): name for name, port in configured.items()},
            ),
            errors=errors,
        )
