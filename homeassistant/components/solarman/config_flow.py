"""Config flow for solarman integration."""

import logging
from typing import Any, override

import probatio
from solarman_opendata.solarman import Solarman

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_MAC, CONF_MODEL, CONF_TYPE
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_PRODUCT_TYPE,
    CONF_SERIAL,
    CONF_SN,
    DEFAULT_PORT,
    DOMAIN,
    MODEL_NAME_MAP,
)

_LOGGER = logging.getLogger(__name__)


class SolarmanConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Solarman."""

    VERSION = 1

    host: str | None = None
    model: str | None = None
    device_sn: str | None = None
    mac: str | None = None
    client: Solarman | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step via user interface."""
        errors = {}
        if user_input is not None:
            self.host = user_input[CONF_HOST]

            self.client = Solarman(
                async_get_clientsession(self.hass), self.host, DEFAULT_PORT
            )

            try:
                config_data = await self.client.get_config()
            except TimeoutError:
                errors["base"] = "timeout"
            except ConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unknown error occurred while verifying device")
                errors["base"] = "unknown"
            else:
                device_info = config_data.get(CONF_DEVICE, config_data)

                if device_info[CONF_TYPE] not in MODEL_NAME_MAP:
                    return self.async_abort(reason="unsupported_device")

                self.device_sn = device_info[CONF_SN]
                self.model = device_info[CONF_TYPE]
                self.mac = dr.format_mac(device_info[CONF_MAC])

                await self.async_set_unique_id(self.device_sn)
                self._abort_if_unique_id_configured()

                if not errors:
                    return self.async_create_entry(
                        title=f"{MODEL_NAME_MAP[self.model]} ({self.host})",
                        data={
                            CONF_HOST: self.host,
                            CONF_SN: self.device_sn,
                            CONF_MODEL: self.model,
                            CONF_MAC: self.mac,
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOST): str,
                }
            ),
            errors=errors,
        )

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle zeroconf discovery."""
        model = discovery_info.properties.get(CONF_PRODUCT_TYPE)
        device_sn = discovery_info.properties.get(CONF_SERIAL)
        if model not in MODEL_NAME_MAP or not device_sn:
            return self.async_abort(reason="unsupported_device")

        self.host = discovery_info.host
        self.model = model
        self.device_sn = device_sn

        self.client = Solarman(
            async_get_clientsession(self.hass), self.host, DEFAULT_PORT
        )

        try:
            config_data = await self.client.get_config()
        except TimeoutError:
            return self.async_abort(reason="timeout")
        except ConnectionError:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unknown error occurred while verifying device")
            return self.async_abort(reason="unknown")

        device_info = config_data.get(CONF_DEVICE, config_data)
        self.mac = dr.format_mac(device_info[CONF_MAC])

        await self.async_set_unique_id(self.device_sn)
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.host})

        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm discovery."""
        assert self.host
        assert self.model
        assert self.device_sn

        if user_input is not None:
            return self.async_create_entry(
                title=f"{MODEL_NAME_MAP[self.model]} ({self.host})",
                data={
                    CONF_HOST: self.host,
                    CONF_SN: self.device_sn,
                    CONF_MODEL: self.model,
                    CONF_MAC: self.mac,
                },
            )

        name = f"{self.model} ({self.device_sn})"
        self.context["title_placeholders"] = {"name": name}

        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "model": self.model,
                "sn": self.device_sn,
                "host": self.host,
                "mac": self.mac or "",
            },
        )
