"""Config flow for the Airobot integration."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import Any, override

from modbus_connection import ModbusTcpParams
import probatio
from pyairobotmodbus import DEFAULT_PORT, DEFAULT_UNIT_ID, AirobotModbusClient
from pyairobotmodbus.exceptions import (
    AirobotError as VUError,
    AirobotInvalidDataError,
    AirobotReadError,
)
from pyairobotmodbus.models import AirobotIdentity
from pyairobotrest import AirobotClient
from pyairobotrest.exceptions import (
    AirobotAuthError,
    AirobotConnectionError,
    AirobotError,
    AirobotTimeoutError,
)

from homeassistant.components.modbus import (
    ModbusDeviceInUseError,
    async_get_temporary_unit,
)
from homeassistant.config_entries import (
    SOURCE_DHCP,
    ConfigFlow as BaseConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    CONF_DEVICE_TYPE,
    DEVICE_TYPE_THERMOSTAT,
    DEVICE_TYPE_VENTILATION,
    DOMAIN,
    INVALID_VU_SERIAL,
)

_LOGGER = logging.getLogger(__name__)

DISCOVERY_RETRY_DELAY = 1

STEP_THERMOSTAT_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)

STEP_VENTILATION_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
    }
)


@dataclass
class DeviceInfo:
    """Device information."""

    title: str
    device_id: str


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> DeviceInfo:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_THERMOSTAT_DATA_SCHEMA with values provided by the user.
    """
    session = async_get_clientsession(hass)

    client = AirobotClient(
        host=data[CONF_HOST],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        session=session,
    )

    try:
        # Try to fetch data to validate connection and authentication
        status, settings = await asyncio.gather(
            client.get_statuses(), client.get_settings()
        )
    except AirobotAuthError as err:
        raise InvalidAuth from err
    except (
        AirobotConnectionError,
        AirobotTimeoutError,
        AirobotError,
        TimeoutError,
    ) as err:
        raise CannotConnect from err

    # Use device name or device ID as title
    title = settings.device_name or status.device_id

    return DeviceInfo(title=title, device_id=status.device_id)


async def validate_ventilation_input(
    hass: HomeAssistant, host: str, *, discovery: bool = False
) -> AirobotIdentity:
    """Read the unit's identity and validate sensor access before setup."""
    params = ModbusTcpParams(host=host, port=DEFAULT_PORT)
    try:
        async with async_get_temporary_unit(hass, params, DEFAULT_UNIT_ID) as unit:
            client = AirobotModbusClient(unit)
            retry = discovery
            while True:
                try:
                    identity = await client.async_get_identity()
                except (AirobotReadError, AirobotInvalidDataError) as err:
                    if not retry:
                        raise CannotIdentify from err
                    # DHCP may not report the same address again after a busy response.
                    retry = False
                    await asyncio.sleep(DISCOVERY_RETRY_DELAY)
                else:
                    break
            if identity.serial_number == INVALID_VU_SERIAL:
                raise CannotIdentify
            if not discovery:
                await client.async_get_data()
            return identity
    except (VUError, ModbusDeviceInUseError) as err:
        raise CannotConnect from err


class AirobotConfigFlow(BaseConfigFlow, domain=DOMAIN):
    """Handle a config flow for Airobot."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovered_host: str
        self._discovered_mac: str | None = None
        self._discovered_device_id: str | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step - show menu to choose device type."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["thermostat", "ventilation"],
        )

    async def async_step_thermostat(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle thermostat setup."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Use device ID as unique ID to prevent duplicates
                await self.async_set_unique_id(info.device_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=info.title,
                    data={
                        **user_input,
                        CONF_DEVICE_TYPE: DEVICE_TYPE_THERMOSTAT,
                    },
                )

        return self.async_show_form(
            step_id="thermostat",
            data_schema=STEP_THERMOSTAT_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_ventilation(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle ventilation unit setup."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                identity = await validate_ventilation_input(
                    self.hass, user_input[CONF_HOST]
                )
            except CannotIdentify:
                errors["base"] = "unidentified_ventilation_unit"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(identity.serial_number)
                self._abort_if_unique_id_configured(updates=user_input)
                return self._async_create_ventilation_entry(
                    user_input[CONF_HOST], identity
                )

        return self.async_show_form(
            step_id="ventilation",
            data_schema=STEP_VENTILATION_DATA_SCHEMA,
            errors=errors,
        )

    def _async_create_ventilation_entry(
        self, host: str, identity: AirobotIdentity
    ) -> ConfigFlowResult:
        """Create a ventilation entry with its serial number in the title."""
        return self.async_create_entry(
            title=f"Airobot Ventilation {identity.serial_number}",
            data={CONF_HOST: host, CONF_DEVICE_TYPE: DEVICE_TYPE_VENTILATION},
        )

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle DHCP discovery."""
        self._discovered_host = discovery_info.ip
        hostname = discovery_info.hostname.lower()

        if hostname == "airobot-ventilation":
            try:
                identity = await validate_ventilation_input(
                    self.hass, discovery_info.ip, discovery=True
                )
            except CannotIdentify:
                return self.async_abort(reason="unidentified_ventilation_unit")
            except CannotConnect:
                return self.async_abort(reason="cannot_connect")

            # Replace a pending discovery if the same unit moved to a new address.
            for flow in self._async_in_progress(
                match_context={
                    "source": SOURCE_DHCP,
                    "unique_id": identity.serial_number,
                }
            ):
                if flow["context"]["title_placeholders"]["host"] != discovery_info.ip:
                    self.hass.config_entries.flow.async_abort(flow["flow_id"])
            self.context["title_placeholders"] = {
                "host": discovery_info.ip,
                "serial_number": identity.serial_number,
            }
            await self.async_set_unique_id(identity.serial_number)
            self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
            return await self.async_step_vu_dhcp_confirm()

        self._discovered_mac = discovery_info.macaddress

        # Extract device_id from hostname (format: airobot-thermostat-t01xxxxxx)
        device_id = hostname.replace("airobot-thermostat-", "").upper()
        self._discovered_device_id = device_id
        # Set unique_id to device_id for duplicate detection
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})

        # Show the confirmation form
        return await self.async_step_dhcp_confirm()

    async def async_step_dhcp_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle DHCP discovery confirmation - ask for credentials only."""
        errors: dict[str, str] = {}

        if user_input is not None:
            # Combine discovered host and device_id with user-provided password
            data = {
                CONF_HOST: self._discovered_host,
                CONF_USERNAME: self._discovered_device_id,
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }

            try:
                info = await validate_input(self.hass, data)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Store MAC address and device type in config entry data
                if self._discovered_mac:
                    data[CONF_MAC] = self._discovered_mac
                data[CONF_DEVICE_TYPE] = DEVICE_TYPE_THERMOSTAT

                return self.async_create_entry(title=info.title, data=data)

        # Only ask for password since we already have the device_id from discovery
        return self.async_show_form(
            step_id="dhcp_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                }
            ),
            description_placeholders={
                "host": self._discovered_host or "",
                "device_id": self._discovered_device_id or "",
            },
            errors=errors,
        )

    async def async_step_vu_dhcp_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle DHCP discovery confirmation for ventilation unit."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                identity = await validate_ventilation_input(
                    self.hass, self._discovered_host
                )
            except CannotIdentify:
                errors["base"] = "unidentified_ventilation_unit"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # The address may have changed hands while confirmation was open.
                if identity.serial_number != self.unique_id:
                    return self.async_abort(reason="wrong_ventilation_unit")
                self._abort_if_unique_id_configured()
                return self._async_create_ventilation_entry(
                    self._discovered_host, identity
                )

        return self.async_show_form(
            step_id="vu_dhcp_confirm",
            description_placeholders=self.context["title_placeholders"],
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the integration."""
        reconfigure_entry = self._get_reconfigure_entry()

        if reconfigure_entry.data.get(CONF_DEVICE_TYPE) == DEVICE_TYPE_VENTILATION:
            return await self.async_step_reconfigure_ventilation(user_input)

        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Verify the device ID matches the existing config entry
                await self.async_set_unique_id(info.device_id)
                self._abort_if_unique_id_mismatch(reason="wrong_device")

                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates=user_input,
                    title=info.title,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_THERMOSTAT_DATA_SCHEMA, reconfigure_entry.data
            ),
            errors=errors,
        )

    async def async_step_reconfigure_ventilation(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration for ventilation unit."""
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            try:
                identity = await validate_ventilation_input(
                    self.hass, user_input[CONF_HOST]
                )
            except CannotIdentify:
                errors["base"] = "unidentified_ventilation_unit"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(identity.serial_number)
                self._abort_if_unique_id_mismatch(reason="wrong_ventilation_unit")
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates=user_input,
                )

        return self.async_show_form(
            step_id="reconfigure_ventilation",
            data_schema=self.add_suggested_values_to_schema(
                STEP_VENTILATION_DATA_SCHEMA, reconfigure_entry.data
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication upon an API authentication error."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication dialog."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            # Combine existing data with new password
            data = {
                CONF_HOST: reauth_entry.data[CONF_HOST],
                CONF_USERNAME: reauth_entry.data[CONF_USERNAME],
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }

            try:
                await validate_input(self.hass, data)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                }
            ),
            description_placeholders={
                "username": reauth_entry.data[CONF_USERNAME],
                "host": reauth_entry.data[CONF_HOST],
            },
            errors=errors,
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class CannotIdentify(HomeAssistantError):
    """The ventilation unit did not return a valid serial number."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""
