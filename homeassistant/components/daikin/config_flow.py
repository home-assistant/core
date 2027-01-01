"""Config flow for the Daikin platform."""

import asyncio
from collections.abc import Mapping
import logging
from typing import Any, override
from uuid import uuid4

from aiohttp import ClientError, web_exceptions
import probatio
from pydaikin.daikin_base import Appliance
from pydaikin.daikin_brp072c import DaikinBRP072C
from pydaikin.daikin_skyfi import DaikinSkyFi
from pydaikin.discovery import Discovery, is_unsupported
from pydaikin.exceptions import DaikinException, DaikinUnsupportedError
from pydaikin.factory import DaikinFactory

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PASSWORD, CONF_UUID
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util.ssl import client_context_no_verify

from .const import DOMAIN, KEY_MAC, TIMEOUT_SEC
from .coordinator import DaikinConfigEntry

_LOGGER = logging.getLogger(__name__)

DAIKIN_DISCOVERY_LOCK = "daikin_discovery_lock"


def _is_entry_device(entry: DaikinConfigEntry, mac: str) -> bool:
    """Return whether the adapter that answered is the device of the entry.

    Setup migrates the unique ID to the MAC address the adapter reports only
    after it has connected. An entry that has not been set up since can still
    have a host or a MAC address in another format as its unique ID, so the
    MAC address stored with the entry is accepted as well.
    """
    known = {entry.unique_id, entry.data.get(KEY_MAC)}
    return format_mac(mac) in {format_mac(value) for value in known if value}


class FlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the Daikin config flow."""
        self.host: str | None = None
        self._reauth_uuid: str | None = None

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

    async def _connect(
        self, host: str, key: str | None, uuid: str | None, password: str | None
    ) -> tuple[Appliance | None, dict[str, str]]:
        """Connect to the adapter, return the device or the errors to show."""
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
        except DaikinUnsupportedError as err:
            raise AbortFlow("unsupported_device") from err
        except TimeoutError, ClientError:
            self.host = None
            return None, {"base": "cannot_connect"}
        except web_exceptions.HTTPForbidden:
            return None, {"base": "invalid_auth"}
        except DaikinException:
            return None, {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error creating device")
            return None, {"base": "unknown"}
        return device, {}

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

        device, errors = await self._connect(host, key, uuid, password)
        if device is None:
            return self.async_show_form(
                step_id="user", data_schema=self.schema, errors=errors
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

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication after the adapter rejected the credentials."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new API key or password."""
        reauth_entry = self._get_reauth_entry()
        host: str = reauth_entry.data[CONF_HOST]
        # An entry uses either a password (SKYFi) or an API key (BRP072C)
        field = CONF_PASSWORD if reauth_entry.data.get(CONF_PASSWORD) else CONF_API_KEY
        errors: dict[str, str] = {}

        if user_input is not None:
            key = uuid = password = None
            adapter: type[Appliance]
            if field == CONF_API_KEY:
                key = user_input[field]
                adapter = DaikinBRP072C
                # Keep the UUID that is already registered with the adapter,
                # and do not register a new one for every attempt
                uuid = reauth_entry.data.get(CONF_UUID)
                if not uuid:
                    if self._reauth_uuid is None:
                        self._reauth_uuid = str(uuid4())
                    uuid = self._reauth_uuid
            else:
                password = user_input[field]
                adapter = DaikinSkyFi
            if not user_input[field]:
                # Without a credential the library would try the adapters that
                # need none
                errors = {"base": "invalid_auth"}
            else:
                device, errors = await self._connect(host, key, uuid, password)
                if device is not None and not isinstance(device, adapter):
                    # The library fell back to an adapter type that does not
                    # check the credential
                    device, errors = None, {"base": "cannot_connect"}
                if device is not None:
                    # The adapter has registered the UUID by now, the device
                    # can only be compared afterwards
                    await self.async_set_unique_id(device.mac)
                    if not _is_entry_device(reauth_entry, device.mac):
                        return self.async_abort(reason="unique_id_mismatch")
                    return self.async_update_reload_and_abort(
                        reauth_entry,
                        data_updates={field: user_input[field], CONF_UUID: uuid},
                    )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(field)): str}
            ),
            description_placeholders={"host": host},
            errors=errors,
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
        # Only accept an unambiguous reply from the discovered host.
        matches = [
            device for device in devices if device.get("ip") == discovery_info.host
        ]
        if len(matches) != 1:
            _LOGGER.debug(
                "Expected one discovery reply from %s, found %d",
                discovery_info.host,
                len(matches),
            )
            return self.async_abort(reason="cannot_connect")
        device = matches[0]
        if is_unsupported(device):
            return self.async_abort(reason="unsupported_device")
        entry = await self.async_set_unique_id(device[KEY_MAC])
        # The unit reports its own MAC, which proves nothing: an entry with
        # credentials keeps its host, they would be sent to the new address.
        # This can be relaxed for BRP072C once pydaikin can pin its certificate.
        updates = (
            None
            if entry and (entry.data.get(CONF_API_KEY) or entry.data.get(CONF_PASSWORD))
            else {CONF_HOST: discovery_info.host}
        )
        self._abort_if_unique_id_configured(updates=updates)
        self.host = discovery_info.host
        return await self.async_step_user()
