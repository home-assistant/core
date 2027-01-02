"""Config flow to configure the eGauge integration."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, override

from egauge_async.exceptions import (
    EgaugeAuthenticationError,
    EgaugeException,
    EgaugePermissionError,
)
from egauge_async.json.client import EgaugeJsonClient
from egauge_async.json.models import RegisterType
from httpx2 import ConnectError
import probatio

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import selector
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.util import dt as dt_util

from .const import (
    CONF_INVERT_BASELINES,
    CONF_INVERT_REGISTERS,
    DOMAIN,
    INVERT_BASELINE_COUNTER,
    INVERT_BASELINE_SINCE,
    LOGGER,
)
from .coordinator import EgaugeConfigEntry

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Required(CONF_SSL, default=True): bool,
        probatio.Required(CONF_VERIFY_SSL, default=False): bool,
    }
)
STEP_REAUTH_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)


class EgaugeFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle an eGauge config flow."""

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: EgaugeConfigEntry,
    ) -> OptionsFlowWithReload:
        """Return the options flow."""
        return EgaugeOptionsFlowHandler()

    async def _async_validate_input(
        self, data: Mapping[str, Any], errors: dict[str, str]
    ) -> tuple[str, str] | None:
        """Return the serial number and hostname, or None and fill in errors."""
        client = EgaugeJsonClient(
            host=data[CONF_HOST],
            username=data[CONF_USERNAME],
            password=data[CONF_PASSWORD],
            client=get_async_client(self.hass, verify_ssl=data[CONF_VERIFY_SSL]),
            use_ssl=data[CONF_SSL],
        )
        try:
            serial_number = await client.get_device_serial_number()
            hostname = await client.get_hostname()
        except EgaugeAuthenticationError:
            errors["base"] = "invalid_auth"
        except EgaugePermissionError:
            errors["base"] = "missing_permission"
        except ConnectError:
            errors["base"] = "cannot_connect"
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            return serial_number, hostname
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initiated by the user."""
        errors: dict[str, str] = {}

        if user_input is not None and (
            info := await self._async_validate_input(user_input, errors)
        ):
            serial_number, hostname = info
            await self.async_set_unique_id(serial_number)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=hostname, data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication upon an authentication error."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication with a new password."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None and (
            info := await self._async_validate_input(
                {**reauth_entry.data, **user_input}, errors
            )
        ):
            await self.async_set_unique_id(info[0])
            self._abort_if_unique_id_mismatch()
            return self.async_update_reload_and_abort(
                reauth_entry, data_updates=user_input
            )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "host": reauth_entry.data[CONF_HOST],
                "username": reauth_entry.data[CONF_USERNAME],
            },
        )


class EgaugeOptionsFlowHandler(OptionsFlowWithReload):
    """Handle an eGauge options flow."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick which registers report an inverted sign."""
        if user_input is not None:
            return self.async_create_entry(
                data=await self._async_options(user_input[CONF_INVERT_REGISTERS])
            )

        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")

        register_info = await self._async_read(
            lambda client: client.get_register_info()
        )

        # Read fresh, so a register removed since setup is not offered and one
        # added since setup is; saving reloads the entry, which builds its sensors.
        registers = sorted(
            name
            for name, info in register_info.items()
            if info.type == RegisterType.POWER
        )
        current = [
            name
            for name in self.config_entry.options.get(CONF_INVERT_REGISTERS, [])
            if name in registers
        ]

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(CONF_INVERT_REGISTERS, default=current): (
                        selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=registers,
                                multiple=True,
                                mode=selector.SelectSelectorMode.LIST,
                            )
                        )
                    )
                }
            ),
        )

    async def _async_options(self, selected: list[str]) -> dict[str, Any]:
        """Return the options to store for the selected registers.

        An inverted energy sensor counts from the moment its register was
        inverted, so a newly selected register records the counter it starts
        from and when. A register that stays selected keeps its baseline.
        """
        stored = self.config_entry.options.get(CONF_INVERT_BASELINES, {})
        baselines = {name: stored[name] for name in selected if name in stored}
        if new := [name for name in selected if name not in baselines]:
            counters = await self._async_read(
                lambda client: client.get_current_counters()
            )
            since = dt_util.utcnow().isoformat()
            for name in new:
                if name not in counters:
                    raise AbortFlow("cannot_fetch_registers")
                baselines[name] = {
                    INVERT_BASELINE_COUNTER: counters[name],
                    INVERT_BASELINE_SINCE: since,
                }
        return {CONF_INVERT_REGISTERS: selected, CONF_INVERT_BASELINES: baselines}

    async def _async_read[T](
        self, read: Callable[[EgaugeJsonClient], Awaitable[T]]
    ) -> T:
        """Read from the device, aborting the flow if the read fails.

        A fresh client, because EgaugeJsonClient memoises its first register
        list: the coordinator's client was populated during setup, so asking it
        again returns that snapshot without an HTTP request.
        """
        entry = self.config_entry
        client = EgaugeJsonClient(
            host=entry.data[CONF_HOST],
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            client=get_async_client(self.hass, verify_ssl=entry.data[CONF_VERIFY_SSL]),
            use_ssl=entry.data[CONF_SSL],
        )
        try:
            return await read(client)
        except EgaugeAuthenticationError:
            raise AbortFlow("invalid_auth") from None
        except EgaugePermissionError:
            raise AbortFlow("missing_permission") from None
        except EgaugeException, ConnectError:
            raise AbortFlow("cannot_fetch_registers") from None
        except Exception as err:
            LOGGER.exception("Unexpected exception reading eGauge registers")
            raise AbortFlow("unknown") from err
