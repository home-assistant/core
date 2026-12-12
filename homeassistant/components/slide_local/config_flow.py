"""Config flow for slide_local integration."""

import logging
from typing import Any, override

from goslideapi.goslideapi import (
    AuthenticationFailed,
    ClientConnectionError,
    ClientTimeoutError,
    DigestAuthCalcError,
    GoSlideLocal as SlideLocalApi,
)
import probatio

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_VERSION, CONF_HOST, CONF_MAC, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import CONF_INVERT_POSITION, DOMAIN
from .coordinator import SlideConfigEntry

_LOGGER = logging.getLogger(__name__)


class SlideConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for slide_local."""

    _mac: str = ""
    _host: str = ""
    _api_version: int | None = None

    VERSION = 1
    MINOR_VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: SlideConfigEntry,
    ) -> SlideOptionsFlowHandler:
        """Get the options flow for this handler."""
        return SlideOptionsFlowHandler()

    async def async_test_connection(
        self,
        user_input: dict[str, str | int],
        *,
        api_version: int | None = None,
    ) -> dict[str, str]:
        """Test the connection, optionally using a fixed API version."""
        slide = SlideLocalApi()

        if api_version in (None, 2):
            await slide.slide_add(
                user_input[CONF_HOST],
                user_input.get(CONF_PASSWORD, ""),
                2,
            )

            try:
                result = await slide.slide_info(user_input[CONF_HOST])
            except ClientConnectionError, ClientTimeoutError:
                return {"base": "cannot_connect"}
            except AuthenticationFailed, DigestAuthCalcError:
                return {"base": "invalid_auth"}
            except Exception:
                _LOGGER.exception("Exception occurred during connection test")
                return {"base": "unknown"}

            if result is not None:
                self._api_version = 2
                self._mac = format_mac(result["mac"])
                return {}

            if api_version == 2:
                return {"base": "unknown"}

        if api_version in (None, 1):
            await slide.slide_add(
                user_input[CONF_HOST],
                user_input.get(CONF_PASSWORD, ""),
                1,
            )

            try:
                result = await slide.slide_info(user_input[CONF_HOST])
            except ClientConnectionError, ClientTimeoutError:
                return {"base": "cannot_connect"}
            except AuthenticationFailed, DigestAuthCalcError:
                return {"base": "invalid_auth"}
            except Exception:
                _LOGGER.exception("Exception occurred during connection test")
                return {"base": "unknown"}

            if result is None:
                return {"base": "unknown"}

            self._api_version = 1
            self._mac = format_mac(result["mac"])
            return {}

        return {"base": "unknown"}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (errors := await self.async_test_connection(user_input)):
                await self.async_set_unique_id(self._mac)
                self._abort_if_unique_id_configured()
                user_input |= {
                    CONF_MAC: self._mac,
                    CONF_API_VERSION: self._api_version,
                }

                return self.async_create_entry(
                    title=user_input[CONF_HOST],
                    data=user_input,
                    options={CONF_INVERT_POSITION: False},
                )

        if user_input is not None and user_input.get(CONF_HOST) is not None:
            self._host = user_input[CONF_HOST]

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_HOST): str,
                        probatio.Optional(probatio.Secret(CONF_PASSWORD)): str,
                    }
                ),
                {CONF_HOST: self._host},
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the integration."""
        errors: dict[str, str] = {}
        entry: SlideConfigEntry = self._get_reconfigure_entry()

        if user_input is not None:
            user_input.setdefault(CONF_PASSWORD, entry.data.get(CONF_PASSWORD, ""))
            if not (
                errors := await self.async_test_connection(
                    user_input,
                    api_version=entry.data[CONF_API_VERSION],
                )
            ):
                await self.async_set_unique_id(self._mac)
                self._abort_if_unique_id_mismatch(
                    description_placeholders={"mac": self._mac}
                )
                user_input |= {
                    CONF_API_VERSION: entry.data[CONF_API_VERSION],
                }

                return self.async_update_reload_and_abort(
                    entry,
                    data_updates=user_input,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_HOST): str,
                    }
                ),
                {
                    CONF_HOST: entry.data[CONF_HOST],
                    CONF_PASSWORD: entry.data.get(CONF_PASSWORD, ""),
                },
            ),
            errors=errors,
        )

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle zeroconf discovery."""
        # id is in the format 'slide_000000000000'
        return await self._async_handle_discovery(
            str(discovery_info.properties.get("id"))[6:],
            str(discovery_info.ip_address),
        )

    @override
    async def async_step_homekit(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle HomeKit discovery."""
        # name is in the format 'Slide-000000000000._hap._tcp.local.'
        return await self._async_handle_discovery(
            discovery_info.name.split(".", 1)[0][6:],
            str(discovery_info.ip_address),
        )

    async def _async_handle_discovery(self, mac: str, ip: str) -> ConfigFlowResult:
        """Handle a discovered Slide device."""
        discovered_mac = format_mac(mac)

        _LOGGER.debug("Slide device discovered, ip %s", ip)

        existing_entry = next(
            (
                entry
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if entry.unique_id == discovered_mac
            ),
            None,
        )
        if existing_entry is not None and existing_entry.data[CONF_HOST] == ip:
            await self.async_set_unique_id(discovered_mac)
            self._abort_if_unique_id_configured()

        api_version = (
            existing_entry.data[CONF_API_VERSION] if existing_entry is not None else 2
        )
        password = (
            existing_entry.data.get(CONF_PASSWORD, "")
            if existing_entry is not None
            else ""
        )
        if errors := await self.async_test_connection(
            {
                CONF_HOST: ip,
                CONF_PASSWORD: password,
            },
            api_version=api_version,
        ):
            return self.async_abort(
                reason="discovery_connection_failed",
                description_placeholders={
                    "error": errors["base"],
                },
            )

        if self._mac != discovered_mac:
            return self.async_abort(
                reason="discovery_identity_mismatch",
                description_placeholders={
                    "actual_mac": self._mac,
                    "expected_mac": discovered_mac,
                    "host": ip,
                },
            )

        self._mac = discovered_mac
        await self.async_set_unique_id(self._mac)
        self._abort_if_unique_id_configured({CONF_HOST: ip}, reload_on_update=True)

        self._host = ip

        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm discovery."""

        if user_input is not None:
            user_input |= {
                CONF_HOST: self._host,
                CONF_API_VERSION: 2,
                CONF_MAC: format_mac(self._mac),
            }
            return self.async_create_entry(
                title=user_input[CONF_HOST],
                data=user_input,
                options={CONF_INVERT_POSITION: False},
            )

        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={
                "host": self._host,
            },
        )


class SlideOptionsFlowHandler(OptionsFlowWithReload):
    """Handle a options flow for slide_local."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_INVERT_POSITION): bool,
                    }
                ),
                {CONF_INVERT_POSITION: self.config_entry.options[CONF_INVERT_POSITION]},
            ),
        )
