"""Config flow for the sma integration."""

from collections.abc import Mapping
import dataclasses
import logging
import re
from typing import Any, override

import probatio
from pysma import (
    SmaAuthenticationException,
    SmaConnectionException,
    SmaReadException,
    SMAWebConnect,
)
from yarl import URL

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    CONF_DEVICE_TYPE,
    CONF_GROUP,
    CONF_SERIAL,
    DEVICE_TYPE_HOMEMANAGER,
    DEVICE_TYPE_WEBCONNECT,
    DOMAIN,
    GROUPS,
    HOMEMANAGER_DISCOVERY_TIMEOUT,
)
from .speedwire import async_discover_serials

_LOGGER = logging.getLogger(__name__)

# Example hostnames: sma3015638141, sma3015598606-2856
HOSTNAME_SERIAL = re.compile(r"^sma-?(\d+)(?:-|$)", re.IGNORECASE)


STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        probatio.Optional(CONF_SSL, default=False): cv.boolean,
        probatio.Optional(CONF_VERIFY_SSL, default=True): cv.boolean,
        probatio.Optional(CONF_GROUP, default=GROUPS[0]): probatio.In(GROUPS),
        probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD,
                autocomplete="current-password",
            )
        ),
    }
)


STEP_DISCOVERY_CONFIRM_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_SSL, default=False): cv.boolean,
        probatio.Optional(CONF_VERIFY_SSL, default=True): cv.boolean,
        probatio.Optional(CONF_GROUP, default=GROUPS[0]): probatio.In(GROUPS),
        probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD,
                autocomplete="current-password",
            )
        ),
    }
)


async def validate_input(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate the user input allows us to connect."""
    protocol = "https" if user_input[CONF_SSL] else "http"
    host = data[CONF_HOST] if data is not None else user_input[CONF_HOST]
    url = str(URL.build(scheme=protocol, host=host))

    sma = SMAWebConnect(
        session=async_get_clientsession(hass, verify_ssl=user_input[CONF_VERIFY_SSL]),
        url=url,
        **{
            CONF_PASSWORD: user_input[CONF_PASSWORD],
            CONF_GROUP: user_input[CONF_GROUP],
        },
    )

    # new_session raises SmaAuthenticationException on failure
    await sma.new_session()
    try:
        device_info = await sma.device_info()
    finally:
        await sma.close_session()

    return dataclasses.asdict(device_info)


class SmaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for SMA."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize."""
        self._data: dict[str, Any] = {
            CONF_HOST: probatio.UNDEFINED,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_GROUP: GROUPS[0],
            CONF_PASSWORD: probatio.UNDEFINED,
        }
        self._discovery_data: dict[str, Any] = {}
        self._homemanager_serials: list[str] = []

    async def _handle_user_input(
        self, user_input: dict[str, Any], discovery: bool = False
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Handle the user input."""
        errors: dict[str, str] = {}
        device_info: dict[str, str] = {}

        if not discovery:
            self._data[CONF_HOST] = user_input[CONF_HOST]

        self._data[CONF_SSL] = user_input[CONF_SSL]
        self._data[CONF_VERIFY_SSL] = user_input[CONF_VERIFY_SSL]
        self._data[CONF_GROUP] = user_input[CONF_GROUP]
        self._data[CONF_PASSWORD] = user_input[CONF_PASSWORD]

        try:
            device_info = await validate_input(
                self.hass, user_input=user_input, data=self._data
            )
        except SmaConnectionException:
            errors["base"] = "cannot_connect"
        except SmaAuthenticationException:
            errors["base"] = "invalid_auth"
        except SmaReadException:
            errors["base"] = "cannot_retrieve_device_info"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"

        return errors, device_info

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """First step in config flow: choose the SMA device type."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["webconnect", "homemanager"],
        )

    async def async_step_homemanager(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Discover SMA Home Manager 2.0 devices via Speedwire multicast."""
        try:
            serials = await async_discover_serials(
                self.hass, HOMEMANAGER_DISCOVERY_TIMEOUT
            )
        except OSError as err:
            # Expected when the port is busy; the abort explains it to the user.
            _LOGGER.debug("Could not listen for Speedwire multicast telegrams: %s", err)
            return self.async_abort(reason="cannot_bind")

        if not serials:
            return self.async_abort(reason="no_homemanager_found")

        configured = {
            entry.unique_id
            for entry in self._async_current_entries(include_ignore=False)
        }
        self._homemanager_serials = sorted(
            str(serial) for serial in serials if str(serial) not in configured
        )
        if not self._homemanager_serials:
            return self.async_abort(reason="already_configured")
        if len(self._homemanager_serials) == 1:
            return await self._async_create_homemanager(self._homemanager_serials[0])
        return await self.async_step_homemanager_select()

    async def async_step_homemanager_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick one of several discovered Home Manager 2.0 devices."""
        if user_input is not None:
            return await self._async_create_homemanager(user_input[CONF_SERIAL])

        return self.async_show_form(
            step_id="homemanager_select",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_SERIAL): SelectSelector(
                        SelectSelectorConfig(
                            options=self._homemanager_serials,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )

    async def _async_create_homemanager(self, serial: str) -> ConfigFlowResult:
        """Create the config entry for a Home Manager 2.0."""
        await self.async_set_unique_id(serial, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"SMA Home Manager 2.0 ({serial})",
            data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: serial},
        )

    async def async_step_webconnect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a Sunny Boy / Webconnect device by host and password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, device_info = await self._handle_user_input(user_input=user_input)

            if not errors:
                await self.async_set_unique_id(
                    str(device_info["serial"]), raise_on_progress=False
                )
                self._abort_if_unique_id_configured(updates=self._data)

                return self.async_create_entry(
                    title=self._data[CONF_HOST],
                    data={**self._data, CONF_DEVICE_TYPE: DEVICE_TYPE_WEBCONNECT},
                )

        return self.async_show_form(
            step_id="webconnect",
            data_schema=self.add_suggested_values_to_schema(
                data_schema=STEP_USER_DATA_SCHEMA,
                suggested_values=user_input,
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the integration."""
        errors: dict[str, str] = {}
        reconf_entry = self._get_reconfigure_entry()
        if reconf_entry.data.get(CONF_DEVICE_TYPE) == DEVICE_TYPE_HOMEMANAGER:
            # A Home Manager is push-only and has no credentials to change.
            return self.async_abort(reason="reconfigure_homemanager")
        if user_input is not None:
            errors, device_info = await self._handle_user_input(
                user_input={
                    **reconf_entry.data,
                    **user_input,
                }
            )

            if not errors:
                await self.async_set_unique_id(
                    str(device_info["serial"]), raise_on_progress=False
                )
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    reconf_entry,
                    data_updates={
                        CONF_HOST: user_input[CONF_HOST],
                        CONF_SSL: user_input[CONF_SSL],
                        CONF_VERIFY_SSL: user_input[CONF_VERIFY_SSL],
                        CONF_GROUP: user_input[CONF_GROUP],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                data_schema=STEP_USER_DATA_SCHEMA,
                suggested_values=user_input or dict(reconf_entry.data),
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauth on credential failure."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prepare reauth."""
        errors: dict[str, str] = {}
        if user_input is not None:
            reauth_entry = self._get_reauth_entry()
            errors, _ = await self._handle_user_input(
                user_input={
                    **reauth_entry.data,
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
            )

            if not errors:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    ),
                }
            ),
            errors=errors,
        )

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle DHCP discovery."""
        self._discovery_data[CONF_HOST] = discovery_info.ip
        self._discovery_data[CONF_MAC] = format_mac(discovery_info.macaddress)
        self._discovery_data[CONF_NAME] = discovery_info.hostname
        self._data[CONF_HOST] = discovery_info.ip
        self._data[CONF_MAC] = format_mac(self._discovery_data[CONF_MAC])

        _LOGGER.debug(
            "DHCP discovery detected SMA device: %s, IP: %s, MAC: %s",
            self._discovery_data[CONF_NAME],
            self._discovery_data[CONF_HOST],
            self._discovery_data[CONF_MAC],
        )

        if not (match := HOSTNAME_SERIAL.match(discovery_info.hostname)):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(match.group(1))
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: self._data[CONF_HOST], CONF_MAC: self._data[CONF_MAC]}
        )

        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm discovery."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, _ = await self._handle_user_input(
                user_input=user_input, discovery=True
            )

            if not errors:
                return self.async_create_entry(
                    title=self._data[CONF_HOST],
                    data={**self._data, CONF_DEVICE_TYPE: DEVICE_TYPE_WEBCONNECT},
                )

        return self.async_show_form(
            step_id="discovery_confirm",
            data_schema=self.add_suggested_values_to_schema(
                data_schema=STEP_DISCOVERY_CONFIRM_DATA_SCHEMA,
                suggested_values=user_input,
            ),
            description_placeholders={"host": self._data[CONF_HOST]},
            errors=errors,
        )
