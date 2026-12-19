"""Config flow for Nibe Heat Pump integration."""

from datetime import timedelta
from typing import Any, override

from nibe.connection.modbus import Modbus
from nibe.connection.nibegw import NibeGW
from nibe.exceptions import (
    AddressInUseException,
    CoilNotFoundException,
    CoilWriteSendException,
    ReadException,
    ReadSendException,
    WriteException,
)
from nibe.heatpump import HeatPump, Model
import probatio
import yarl

from homeassistant.components.http import auth as http_auth
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_IP_ADDRESS, CONF_MODEL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_CONNECTION_TYPE,
    CONF_CONNECTION_TYPE_MODBUS,
    CONF_CONNECTION_TYPE_NIBEGW,
    CONF_LISTENING_PORT,
    CONF_MODBUS_UNIT,
    CONF_MODBUS_URL,
    CONF_REMOTE_READ_PORT,
    CONF_REMOTE_WRITE_PORT,
    CONF_WORD_SWAP,
    DOMAIN,
    LOGGER,
)
from .coordinator import NibeHeatpumpConfigEntry
from .http import LOG_SET_URL, supports_log_set

PORT_SELECTOR = probatio.All(
    selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=1, step=1, max=65535, mode=selector.NumberSelectorMode.BOX
        )
    ),
    probatio.Coerce(int),
)

STEP_NIBEGW_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_MODEL): probatio.In(list(Model.__members__)),
        probatio.Required(CONF_IP_ADDRESS): selector.TextSelector(),
        probatio.Required(CONF_LISTENING_PORT, default=9999): PORT_SELECTOR,
        probatio.Required(CONF_REMOTE_READ_PORT, default=9999): PORT_SELECTOR,
        probatio.Required(CONF_REMOTE_WRITE_PORT, default=10000): PORT_SELECTOR,
    }
)


STEP_MODBUS_CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_MODBUS_URL): selector.TextSelector(),
        probatio.Required(CONF_MODBUS_UNIT, default=0): probatio.All(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            probatio.Coerce(int),
        ),
    }
)

STEP_MODBUS_DATA_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_MODEL): probatio.In(list(Model.__members__))}
).extend(STEP_MODBUS_CONNECTION_SCHEMA.schema)


STEP_MODBUS_PLACEHOLDERS = {
    "tcp": "tcp://[HOST]:[PORT]",
    "serial": "serial://[LOCAL DEVICE]",
    "rfc2217": "rfc2217://[HOST]:[PORT]",
}


class FieldError(Exception):
    """Field with invalid data."""

    def __init__(self, message: str, field: str, error: str) -> None:
        """Set up error."""
        super().__init__(message)
        self.field = field
        self.error = error


async def validate_nibegw_input(
    hass: HomeAssistant, data: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Validate the user input allows us to connect."""

    heatpump = HeatPump(Model[data[CONF_MODEL]])
    await heatpump.initialize()

    connection = NibeGW(
        heatpump,
        data[CONF_IP_ADDRESS],
        data[CONF_REMOTE_READ_PORT],
        data[CONF_REMOTE_WRITE_PORT],
        listening_port=data[CONF_LISTENING_PORT],
    )

    try:
        await connection.start()
    except AddressInUseException as exception:
        raise FieldError(
            "Address already in use", "listening_port", "address_in_use"
        ) from exception

    if heatpump.word_swap is None:
        heatpump.word_swap = True

    try:
        await connection.verify_connectivity()
    except (ReadSendException, CoilWriteSendException) as exception:
        raise FieldError(str(exception), CONF_IP_ADDRESS, "address") from exception
    except CoilNotFoundException as exception:
        raise FieldError("Coils not found", "base", "model") from exception
    except ReadException as exception:
        raise FieldError("Timeout on read from pump", "base", "read") from exception
    except WriteException as exception:
        raise FieldError("Timeout on writing to pump", "base", "write") from exception
    finally:
        await connection.stop()

    return f"{data[CONF_MODEL]} at {data[CONF_IP_ADDRESS]}", {
        **data,
        CONF_WORD_SWAP: heatpump.word_swap,
        CONF_CONNECTION_TYPE: CONF_CONNECTION_TYPE_NIBEGW,
    }


async def validate_modbus_input(
    hass: HomeAssistant, data: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Validate the user input allows us to connect."""

    heatpump = HeatPump(Model[data[CONF_MODEL]])
    await heatpump.initialize()

    try:
        connection = Modbus(
            heatpump,
            data[CONF_MODBUS_URL],
            data[CONF_MODBUS_UNIT],
        )
    except ValueError as exc:
        raise FieldError("Not a valid modbus url", CONF_MODBUS_URL, "url") from exc

    await connection.start()

    try:
        await connection.verify_connectivity()
    except (ReadSendException, CoilWriteSendException) as exception:
        raise FieldError(str(exception), CONF_MODBUS_URL, "address") from exception
    except CoilNotFoundException as exception:
        raise FieldError("Coils not found", "base", "model") from exception
    except ReadException as exception:
        raise FieldError("Timeout on read from pump", "base", "read") from exception
    except WriteException as exception:
        raise FieldError("Timeout on writing to pump", "base", "write") from exception
    finally:
        await connection.stop()

    host = yarl.URL(data[CONF_MODBUS_URL]).host
    return f"{data[CONF_MODEL]} at {host}", {
        **data,
        CONF_CONNECTION_TYPE: CONF_CONNECTION_TYPE_MODBUS,
    }


class NibeHeatPumpConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Nibe Heat Pump."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        return self.async_show_menu(step_id="user", menu_options=["modbus", "nibegw"])

    async def async_step_modbus(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the modbus step."""
        if user_input is None:
            return self.async_show_form(
                step_id="modbus",
                data_schema=STEP_MODBUS_DATA_SCHEMA,
                description_placeholders=STEP_MODBUS_PLACEHOLDERS,
            )

        self._async_abort_entries_match(
            {
                CONF_MODBUS_URL: user_input[CONF_MODBUS_URL],
                CONF_MODBUS_UNIT: user_input[CONF_MODBUS_UNIT],
            }
        )

        errors = {}

        try:
            title, data = await validate_modbus_input(self.hass, user_input)
        except FieldError as exception:
            LOGGER.debug("Validation error %s", exception)
            errors[exception.field] = exception.error
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            # Another flow may have added the same pump while this one connected
            self._async_abort_entries_match(
                {
                    CONF_MODBUS_URL: user_input[CONF_MODBUS_URL],
                    CONF_MODBUS_UNIT: user_input[CONF_MODBUS_UNIT],
                }
            )
            return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id="modbus",
            data_schema=STEP_MODBUS_DATA_SCHEMA,
            errors=errors,
            description_placeholders=STEP_MODBUS_PLACEHOLDERS,
        )

    async def async_step_nibegw(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the nibegw step."""
        if user_input is None:
            return self.async_show_form(
                step_id="nibegw", data_schema=STEP_NIBEGW_DATA_SCHEMA
            )

        self._async_abort_entries_match({CONF_IP_ADDRESS: user_input[CONF_IP_ADDRESS]})

        errors = {}

        try:
            title, data = await validate_nibegw_input(self.hass, user_input)
        except FieldError as exception:
            LOGGER.exception("Validation error")
            errors[exception.field] = exception.error
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            # Another flow may have added the same pump while this one connected
            self._async_abort_entries_match(
                {CONF_IP_ADDRESS: user_input[CONF_IP_ADDRESS]}
            )
            return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id="nibegw", data_schema=STEP_NIBEGW_DATA_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the connection."""
        entry = self._get_reconfigure_entry()
        if entry.data[CONF_CONNECTION_TYPE] == CONF_CONNECTION_TYPE_MODBUS:
            return await self.async_step_reconfigure_modbus()
        return self.async_abort(reason="reconfigure_nibegw_unsupported")

    async def async_step_reconfigure_modbus(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the Modbus connection to the pump."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            connection = {
                CONF_MODBUS_URL: user_input[CONF_MODBUS_URL],
                CONF_MODBUS_UNIT: user_input[CONF_MODBUS_UNIT],
            }
            self._async_abort_entries_match(connection)

            try:
                await validate_modbus_input(self.hass, {**entry.data, **connection})
            except FieldError as exception:
                LOGGER.debug("Validation error %s", exception)
                errors[exception.field] = exception.error
            except Exception:  # noqa: BLE001
                LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"

            if not errors:
                self._async_abort_entries_match(connection)
                return self.async_update_reload_and_abort(
                    entry, data_updates=connection
                )

        return self.async_show_form(
            step_id="reconfigure_modbus",
            data_schema=self.add_suggested_values_to_schema(
                STEP_MODBUS_CONNECTION_SCHEMA, user_input or entry.data
            ),
            errors=errors,
            description_placeholders=STEP_MODBUS_PLACEHOLDERS,
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: NibeHeatpumpConfigEntry,
    ) -> NibeHeatPumpOptionsFlow:
        """Get the options flow for this handler."""
        return NibeHeatPumpOptionsFlow()

    @classmethod
    @callback
    @override
    def async_supports_options_flow(cls, config_entry: NibeHeatpumpConfigEntry) -> bool:
        """Return options flow support for this handler."""
        return supports_log_set(config_entry)


class NibeHeatPumpOptionsFlow(OptionsFlow):
    """Offer a LOG.SET for the coils in use."""

    config_entry: NibeHeatpumpConfigEntry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the LOG.SET download, or why it is unavailable."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return await self.async_step_log_set_unavailable()
        return await self.async_step_log_set()

    async def async_step_log_set(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show a link to download the LOG.SET."""
        if user_input is not None:
            return self.async_create_entry(data=dict(self.config_entry.options))

        url = http_auth.async_sign_path(
            self.hass,
            LOG_SET_URL.format(entry_id=self.config_entry.entry_id),
            timedelta(minutes=5),
        )
        return self.async_show_form(
            step_id="log_set",
            description_placeholders={
                # A target keeps the frontend from treating the link as navigation,
                # which closes the flow.
                "link": f'<a href="{url}" target="_blank">LOG.SET</a>',
            },
        )

    async def async_step_log_set_unavailable(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show that the LOG.SET is unavailable."""
        if user_input is not None:
            return self.async_create_entry(data=dict(self.config_entry.options))
        return self.async_show_form(step_id="log_set_unavailable")
