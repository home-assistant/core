"""Config flow for Kodi integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from pykodi import CannotConnectError, InvalidAuthError, Kodi, get_kodi_connection
from yarl import URL

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_TIMEOUT,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .connection import KodiConfigEntry
from .const import (
    CONF_WS_PORT,
    DEFAULT_PORT,
    DEFAULT_SSL,
    DEFAULT_TIMEOUT,
    DEFAULT_WS_PORT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


async def validate_http(hass: HomeAssistant, data):
    """Validate the user input allows us to connect over HTTP."""

    host = data[CONF_HOST]
    port = data[CONF_PORT]
    username = data.get(CONF_USERNAME)
    password = data.get(CONF_PASSWORD)
    ssl = data.get(CONF_SSL)
    session = async_get_clientsession(hass)

    _LOGGER.debug("Connecting to %s:%s over HTTP", host, port)
    khc = get_kodi_connection(
        host, port, None, username, password, ssl, session=session
    )
    kodi = Kodi(khc)
    try:
        await kodi.ping()
    except CannotConnectError as error:
        raise CannotConnect from error
    except InvalidAuthError as error:
        raise InvalidAuth from error


async def validate_ws(hass: HomeAssistant, data):
    """Validate the user input allows us to connect over WS."""
    if not (ws_port := data.get(CONF_WS_PORT)):
        return

    host = data[CONF_HOST]
    port = data[CONF_PORT]
    username = data.get(CONF_USERNAME)
    password = data.get(CONF_PASSWORD)
    ssl = data.get(CONF_SSL)

    session = async_get_clientsession(hass)

    _LOGGER.debug("Connecting to %s:%s over WebSocket", host, ws_port)
    kwc = get_kodi_connection(
        host, port, ws_port, username, password, ssl, session=session
    )
    try:
        await kwc.connect()
        if not kwc.connected:
            _LOGGER.warning("Cannot connect to %s:%s over WebSocket", host, ws_port)
            raise WSCannotConnect
        kodi = Kodi(kwc)
        await kodi.ping()
    except CannotConnectError as error:
        raise WSCannotConnect from error
    except InvalidAuthError as error:
        raise InvalidAuth from error
    finally:
        try:
            await kwc.close()
        except Exception:
            # A failed close must not replace the outcome of the probe
            _LOGGER.debug("Error closing the WebSocket probe", exc_info=True)


class KodiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Kodi."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow."""
        self._host: str | None = None
        self._port: int | None = DEFAULT_PORT
        self._ws_port: int | None = DEFAULT_WS_PORT
        self._name: str | None = None
        self._username: str | None = None
        self._password: str | None = None
        self._ssl: bool | None = DEFAULT_SSL
        self._discovery_name: str | None = None
        self._discovery_hosts: set[str] = set()

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle zeroconf discovery."""
        self._host = discovery_info.host
        self._port = discovery_info.port or DEFAULT_PORT
        self._name = discovery_info.hostname.removesuffix(".local.")
        if not (uuid := discovery_info.properties.get("uuid")):
            return self.async_abort(reason="no_uuid")

        self._discovery_name = discovery_info.name
        # An entry added by hand can have any advertised IP or the host name
        self._discovery_hosts = {
            _host_key(host, self._port)
            for host in (discovery_info.hostname, *discovery_info.addresses)
        }

        await self.async_set_unique_id(uuid)
        self._abort_if_unique_id_configured(
            updates={
                CONF_HOST: self._host,
                CONF_PORT: self._port,
                CONF_NAME: self._name,
            }
        )
        # An entry added by hand has no UUID, so only its address can match
        if self._async_entry_added_by_hand_at_address():
            return self.async_abort(reason="already_configured")

        self.context.update({"title_placeholders": {"name": self._name}})

        try:
            await validate_http(self.hass, self._get_data())
            await validate_ws(self.hass, self._get_data())
        except InvalidAuth:
            return await self.async_step_credentials()
        except WSCannotConnect:
            return await self.async_step_ws_port()
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle user-confirmation of discovered node."""
        if user_input is None:
            assert self._name is not None
            return self.async_show_form(
                step_id="discovery_confirm",
                description_placeholders={"name": self._name},
            )

        return self._create_entry()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors = {}

        if user_input is not None:
            if self._async_address_configured(
                user_input[CONF_HOST], user_input[CONF_PORT]
            ):
                return self.async_abort(reason="already_configured")
            self._host = user_input[CONF_HOST]
            self._port = user_input[CONF_PORT]
            self._ssl = user_input[CONF_SSL]

            try:
                await validate_http(self.hass, self._get_data())
                await validate_ws(self.hass, self._get_data())
            except InvalidAuth:
                return await self.async_step_credentials()
            except WSCannotConnect:
                return await self.async_step_ws_port()
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self._create_entry()

        return self._show_user_form(errors)

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle username and password input."""
        errors = {}

        if user_input is not None:
            self._username = user_input.get(CONF_USERNAME) or None
            self._password = user_input.get(CONF_PASSWORD) or None

            try:
                await validate_http(self.hass, self._get_data())
                await validate_ws(self.hass, self._get_data())
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except WSCannotConnect:
                return await self.async_step_ws_port()
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self._create_entry()

        return self._show_credentials_form(errors)

    async def async_step_ws_port(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle websocket port of discovered node."""
        errors = {}

        if user_input is not None:
            self._ws_port = user_input.get(CONF_WS_PORT)

            # optional ints return 0 rather than None when empty
            if self._ws_port == 0:
                self._ws_port = None

            try:
                await validate_ws(self.hass, self._get_data())
            except WSCannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self._create_entry()

        return self._show_ws_port_form(errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication with new credentials."""
        errors = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            try:
                await validate_http(self.hass, {**reauth_entry.data, **user_input})
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry, data_updates=user_input
                )

        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_USERNAME,
                    description={
                        "suggested_value": reauth_entry.data.get(CONF_USERNAME)
                    },
                ): str,
                probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            description_placeholders={"host": reauth_entry.data[CONF_HOST]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the connection settings."""
        errors = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            # optional ints return 0 rather than None when empty
            data_updates = {
                **user_input,
                CONF_WS_PORT: user_input.get(CONF_WS_PORT) or None,
            }
            if not data_updates.get(CONF_PASSWORD):
                data_updates.pop(CONF_PASSWORD, None)
            data = {**reconfigure_entry.data, **data_updates}
            if self._async_address_used_by_other_entry(reconfigure_entry, data):
                return self.async_abort(reason="already_configured")
            try:
                await validate_http(self.hass, data)
                await validate_ws(self.hass, data)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except WSCannotConnect:
                errors["base"] = "ws_cannot_connect"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Another flow can add or move an entry to this address meanwhile
                if self._async_address_used_by_other_entry(reconfigure_entry, data):
                    return self.async_abort(reason="already_configured")
                return self.async_update_reload_and_abort(
                    reconfigure_entry, data_updates=data_updates
                )

        schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST): str,
                probatio.Required(CONF_PORT): int,
                probatio.Required(CONF_SSL): bool,
                probatio.Optional(CONF_WS_PORT): int,
                probatio.Optional(CONF_USERNAME): str,
                probatio.Optional(probatio.Secret(CONF_PASSWORD)): str,
            }
        )
        suggested_values = {
            **(user_input or reconfigure_entry.data),
            CONF_PASSWORD: None,
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, suggested_values),
            errors=errors,
        )

    @callback
    def _show_credentials_form(
        self, errors: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_USERNAME, description={"suggested_value": self._username}
                ): str,
                probatio.Optional(
                    probatio.Secret(CONF_PASSWORD),
                    description={"suggested_value": self._password},
                ): str,
            }
        )

        return self.async_show_form(
            step_id="credentials", data_schema=schema, errors=errors
        )

    @callback
    def _show_user_form(self, errors=None):
        default_port = self._port or DEFAULT_PORT
        default_ssl = self._ssl or DEFAULT_SSL
        schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST, default=self._host): str,
                probatio.Required(CONF_PORT, default=default_port): int,
                probatio.Required(CONF_SSL, default=default_ssl): bool,
            }
        )

        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors or {}
        )

    @callback
    def _show_ws_port_form(self, errors=None):
        suggestion = self._ws_port or DEFAULT_WS_PORT
        schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_WS_PORT, description={"suggested_value": suggestion}
                ): int
            }
        )

        return self.async_show_form(
            step_id="ws_port", data_schema=schema, errors=errors or {}
        )

    @callback
    def _async_address_used_by_other_entry(
        self, entry: KodiConfigEntry, data: Mapping[str, Any]
    ) -> bool:
        """Return whether another entry has the new host and port of the data."""
        # An entry that keeps its address stays editable next to an entry there
        if (_host_key(data[CONF_HOST], data[CONF_PORT]), data[CONF_PORT]) == (
            _host_key(entry.data[CONF_HOST], entry.data[CONF_PORT]),
            entry.data[CONF_PORT],
        ):
            return False
        return self._async_address_configured(data[CONF_HOST], data[CONF_PORT])

    @callback
    def _async_address_configured(self, host: str, port: int) -> bool:
        """Return whether an entry has the host and port."""
        return any(
            entry.data[CONF_PORT] == port
            and _host_key(entry.data[CONF_HOST], port) == _host_key(host, port)
            for entry in self._async_current_entries(include_ignore=False)
        )

    @callback
    def _async_entry_added_by_hand_at_address(self) -> bool:
        """Return whether an entry without UUID has an advertised host and the port."""
        return any(
            entry.unique_id is None
            and entry.data[CONF_PORT] == self._port
            and _host_key(entry.data[CONF_HOST], entry.data[CONF_PORT])
            in self._discovery_hosts
            for entry in self._async_current_entries(include_ignore=False)
        )

    @callback
    def _create_entry(self):
        # Another flow can add this Kodi while this one waits for the user
        if self.unique_id is None:
            if self._async_address_configured(self._host, self._port):
                return self.async_abort(reason="already_configured")
        elif self._async_entry_added_by_hand_at_address():
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=self._name or self._host,
            data=self._get_data(),
        )

    @callback
    def _get_data(self) -> dict[str, Any]:
        return {
            CONF_NAME: self._name,
            CONF_HOST: self._host,
            CONF_PORT: self._port,
            CONF_WS_PORT: self._ws_port,
            CONF_USERNAME: self._username,
            CONF_PASSWORD: self._password,
            CONF_SSL: self._ssl,
            CONF_TIMEOUT: DEFAULT_TIMEOUT,
        }


def _host_key(host: str, port: int) -> str:
    """Return a normalized host for the address comparisons."""
    # PyKodi puts a bare IPv6 address in brackets in the same way
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    # yarl raises IndexError for some malformed hosts
    try:
        url = URL(f"http://{url_host}:{port}/")
        key = url.raw_host
    except IndexError, ValueError:
        return host
    # A path, query or fragment in the host swallows the port
    if key is None or url.raw_path_qs != "/" or url.raw_fragment:
        return host
    return key if ":" in key else key.rstrip(".")


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class WSCannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect to websocket."""
