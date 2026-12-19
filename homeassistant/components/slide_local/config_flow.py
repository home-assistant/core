"""Config flow for slide_local integration."""

from asyncio import sleep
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
    SOURCE_IGNORE,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_VERSION, CONF_HOST, CONF_MAC, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util.hass_dict import HassKey

from .const import CONF_INVERT_POSITION, DOMAIN
from .coordinator import SlideConfigEntry

_LOGGER = logging.getLogger(__name__)

DISCOVERY_RETRY_DELAY = 5
DISCOVERY_ATTEMPTS = 3
DISCOVERY_PROBES: HassKey[dict[str, str]] = HassKey("slide_local_discovery_probes")


class SlideConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for slide_local."""

    _mac: str = ""
    _host: str = ""
    _api_version: int | None = None
    _retry_connection = False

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
        self, user_input: dict[str, str | int]
    ) -> dict[str, str]:
        """Reusable Auth Helper."""
        self._retry_connection = False
        slide = SlideLocalApi()

        # first test, if API version 2 is working
        await slide.slide_add(
            user_input[CONF_HOST],
            user_input.get(CONF_PASSWORD, ""),
            2,
        )

        try:
            result = await slide.slide_info(user_input[CONF_HOST])
        except ClientConnectionError, ClientTimeoutError:
            self._retry_connection = True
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

        # API version 2 is not working, try API version 1 instead
        await slide.slide_add(
            user_input[CONF_HOST],
            user_input.get(CONF_PASSWORD, ""),
            1,
        )

        try:
            result = await slide.slide_info(user_input[CONF_HOST])
        except ClientConnectionError, ClientTimeoutError:
            self._retry_connection = True
            return {"base": "cannot_connect"}
        except AuthenticationFailed, DigestAuthCalcError:
            return {"base": "invalid_auth"}
        except Exception:
            _LOGGER.exception("Exception occurred during connection test")
            return {"base": "unknown"}

        if result is None:
            # API version 1 isn't working either
            self._retry_connection = True
            return {"base": "unknown"}

        self._api_version = 1
        self._mac = format_mac(result["mac"])

        return {}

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
            connection_data = user_input | {
                CONF_PASSWORD: entry.data.get(CONF_PASSWORD, "")
            }
            if not (errors := await self.async_test_connection(connection_data)):
                await self.async_set_unique_id(self._mac)
                self._abort_if_unique_id_mismatch(
                    description_placeholders={
                        "host": user_input[CONF_HOST],
                        "expected_mac": entry.unique_id or entry.data[CONF_MAC],
                        "mac": self._mac,
                    }
                )
                user_input |= {
                    CONF_API_VERSION: self._api_version,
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
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, discovered_mac
        )
        if entry and (entry.source == SOURCE_IGNORE or entry.data[CONF_HOST] == ip):
            await self.async_set_unique_id(discovered_mac)
            self._abort_if_unique_id_configured()

        probes = self.hass.data.setdefault(DISCOVERY_PROBES, {})
        probes[discovered_mac] = self.flow_id
        try:
            return await self._async_probe_discovery(discovered_mac, ip, probes, entry)
        finally:
            if probes.get(discovered_mac) == self.flow_id:
                del probes[discovered_mac]

    async def _async_probe_discovery(
        self,
        discovered_mac: str,
        ip: str,
        probes: dict[str, str],
        entry: SlideConfigEntry | None,
    ) -> ConfigFlowResult:
        """Verify a discovered address before updating its entry."""
        _LOGGER.debug("Slide device discovered, ip %s", ip)

        original_host = entry.data[CONF_HOST] if entry else None
        connection_data: dict[str, str | int] = {CONF_HOST: ip}
        if entry and CONF_PASSWORD in entry.data:
            connection_data[CONF_PASSWORD] = entry.data[CONF_PASSWORD]
        attempts = DISCOVERY_ATTEMPTS if entry else 1
        for attempt in range(attempts):
            if not (errors := await self.async_test_connection(connection_data)):
                break
            if not self._retry_connection or attempt == attempts - 1:
                break
            await sleep(DISCOVERY_RETRY_DELAY)
            if probes.get(discovered_mac) != self.flow_id or (
                entry and entry.data[CONF_HOST] != original_host
            ):
                return self.async_abort(reason="already_configured")
        if errors:
            return self.async_abort(
                reason="discovery_connection_failed",
                description_placeholders={
                    "error": errors["base"],
                },
            )

        if self._mac != discovered_mac:
            return self.async_abort(
                reason="discovered_mac_mismatch",
                description_placeholders={
                    "ip": ip,
                    "discovered_mac": discovered_mac,
                    "mac": self._mac,
                },
            )

        if probes.get(discovered_mac) != self.flow_id:
            return self.async_abort(reason="already_configured")

        current_entry = await self.async_set_unique_id(discovered_mac)
        if current_entry and (
            entry is not current_entry or current_entry.data[CONF_HOST] != original_host
        ):
            return self.async_abort(reason="already_configured")

        self._abort_if_unique_id_configured({CONF_HOST: ip}, reload_on_update=True)

        if self._api_version != 2:
            return self.async_abort(
                reason="discovery_api_v1", description_placeholders={"host": ip}
            )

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
