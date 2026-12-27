"""Config flow for the Daikin platform."""

import asyncio
import logging
from typing import Any, override
from uuid import uuid4

from aiohttp import ClientError, web_exceptions
import probatio
from pydaikin.daikin_base import Appliance
from pydaikin.discovery import Discovery, is_unsupported
from pydaikin.exceptions import DaikinException, DaikinUnsupportedError
from pydaikin.factory import DaikinFactory

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PASSWORD, CONF_UUID
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util.ssl import client_context_no_verify

from .const import DOMAIN, KEY_MAC, TIMEOUT_SEC

_LOGGER = logging.getLogger(__name__)

DAIKIN_DISCOVERY_LOCK = "daikin_discovery_lock"


class FlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the Daikin config flow."""
        self.host: str | None = None

    @property
    def schema(self) -> probatio.Schema:
        """Return current schema."""
        return probatio.Schema(
            {
                probatio.Required(CONF_HOST, default=self.host): str,
                probatio.Optional(probatio.Secret(CONF_API_KEY)): str,
                probatio.Optional(probatio.Secret(CONF_PASSWORD)): str,
            }
        )

    async def _create_entry(
        self,
        host: str,
        mac: str,
        key: str | None = None,
        uuid: str | None = None,
        password: str | None = None,
    ) -> ConfigFlowResult:
        """Register new entry."""
        if not self.unique_id:
            await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=host,
            data={
                CONF_HOST: host,
                KEY_MAC: mac,
                CONF_API_KEY: key,
                CONF_UUID: uuid,
                CONF_PASSWORD: password,
            },
        )

    async def _create_device(
        self, host: str, key: str | None = None, password: str | None = None
    ) -> ConfigFlowResult:
        """Create device."""
        # BRP07Cxx devices needs uuid together with key
        if key:
            uuid = str(uuid4())
        else:
            uuid = None
            key = None

        if not password:
            password = None

        try:
            async with asyncio.timeout(TIMEOUT_SEC):
                device: Appliance = await DaikinFactory(
                    host,
                    async_get_clientsession(self.hass),
                    key=key,
                    uuid=uuid,
                    password=password,
                    ssl_context=client_context_no_verify(),
                )
        except DaikinUnsupportedError:
            return self.async_abort(reason="unsupported_device")
        except TimeoutError, ClientError:
            self.host = None
            return self.async_show_form(
                step_id="user",
                data_schema=self.schema,
                errors={"base": "cannot_connect"},
            )
        except web_exceptions.HTTPForbidden:
            return self.async_show_form(
                step_id="user",
                data_schema=self.schema,
                errors={"base": "invalid_auth"},
            )
        except DaikinException:
            return self.async_show_form(
                step_id="user",
                data_schema=self.schema,
                errors={"base": "cannot_connect"},
            )
        except Exception:
            _LOGGER.exception("Unexpected error creating device")
            return self.async_show_form(
                step_id="user",
                data_schema=self.schema,
                errors={"base": "unknown"},
            )

        mac = device.mac
        return await self._create_entry(host, mac, key, uuid, password)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """User initiated config flow."""
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=self.schema)
        if user_input.get(CONF_API_KEY) and user_input.get(CONF_PASSWORD):
            self.host = user_input[CONF_HOST]
            return self.async_show_form(
                step_id="user",
                data_schema=self.schema,
                errors={"base": "api_password"},
            )
        return await self._create_device(
            user_input[CONF_HOST],
            user_input.get(CONF_API_KEY),
            user_input.get(CONF_PASSWORD),
        )

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Prepare configuration for a discovered Daikin device."""
        _LOGGER.debug("Zeroconf user_input: %s", discovery_info)
        async with self.hass.data.setdefault(DAIKIN_DISCOVERY_LOCK, asyncio.Lock()):
            devices = await self.hass.async_add_executor_job(
                lambda: Discovery().poll(ip=discovery_info.host)
            )
        device = next(iter(devices), None)
        if device is None:
            _LOGGER.debug(
                (
                    "Could not find MAC-address for %s, make sure the required UDP"
                    " ports are open (see integration documentation)"
                ),
                discovery_info.host,
            )
            return self.async_abort(reason="cannot_connect")
        if is_unsupported(device):
            return self.async_abort(reason="unsupported_device")
        await self.async_set_unique_id(device[KEY_MAC])
        # The unit reports its own MAC, which proves nothing: an entry with
        # credentials keeps its host, they would be sent to the new address.
        # This can be relaxed for BRP072C once pydaikin can pin its certificate.
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, device[KEY_MAC]
        )
        if entry and (entry.data.get(CONF_API_KEY) or entry.data.get(CONF_PASSWORD)):
            return self.async_abort(reason="already_configured")
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.host})
        self.host = discovery_info.host
        return await self.async_step_user()
