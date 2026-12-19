"""Config flow to configure the IPP integration."""

import logging
from typing import Any, override

import probatio
from pyipp import (
    IPP,
    IPPConnectionError,
    IPPConnectionTLSError,
    IPPConnectionUpgradeRequired,
    IPPError,
    IPPParseError,
    IPPResponseError,
    IPPVersionNotSupportedError,
    Printer,
)

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    CONF_SSL,
    CONF_UUID,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import CONF_BASE_PATH, CONF_LEGACY_TLS, CONF_SERIAL, DOMAIN, REQUEST_TIMEOUT
from .coordinator import IPPConfigEntry, ipp_ssl_context

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=631): int,
        probatio.Required(CONF_BASE_PATH, default="/ipp/print"): str,
        probatio.Required(CONF_SSL, default=False): bool,
        probatio.Required(CONF_VERIFY_SSL, default=False): bool,
    }
)


# OpenSSL reasons with a more specific message than "tls_error".
_TLS_ERROR_KEYS = (
    ("CERTIFICATE_VERIFY_FAILED", "tls_certificate"),
    ("WRONG_VERSION_NUMBER", "tls_not_offered"),
    ("RECORD_LAYER_FAILURE", "tls_not_offered"),
    ("PACKET_LENGTH_TOO_LONG", "tls_not_offered"),
    ("HANDSHAKE_FAILURE", "tls_unsupported"),
    ("PROTOCOL_VERSION", "tls_unsupported"),
    ("INSUFFICIENT_SECURITY", "tls_unsupported"),
    ("NO_PROTOCOLS_AVAILABLE", "tls_unsupported"),
    ("UNSUPPORTED_PROTOCOL", "tls_unsupported"),
    ("NO_CIPHERS_AVAILABLE", "tls_unsupported"),
)


# Failures the older cipher suites can fix. The intermediate profile does not
# allow older TLS versions, and insufficient_security means the printer wants
# stronger suites, so neither is among them.
_LEGACY_CIPHER_REASONS = ("HANDSHAKE_FAILURE", "NO_CIPHERS_AVAILABLE")


def _legacy_ciphers_may_help(reason: str) -> bool:
    """Return whether the older cipher suites may fix a failed handshake."""
    return any(code in reason for code in _LEGACY_CIPHER_REASONS)


def _tls_reason_key(reason: str) -> str:
    """Return the translation key for an OpenSSL failure reason."""
    for code, key in _TLS_ERROR_KEYS:
        if code in reason:
            return key
    return "tls_error"


def _tls_error_key(err: IPPConnectionTLSError, verify_ssl: bool = False) -> str:
    """Return the translation key for a failed TLS handshake."""
    _LOGGER.debug("TLS connection to printer failed: %s", err.reason, exc_info=err)
    if verify_ssl and _legacy_ciphers_may_help(err.reason):
        # The older cipher suites are only tried without verification
        return "tls_unsupported_verify_ssl"
    return _tls_reason_key(err.reason)


async def _async_get_printer(
    hass: HomeAssistant, data: dict, legacy_tls: bool
) -> Printer:
    """Connect to the printer and return its attributes."""
    ipp = IPP(
        host=data[CONF_HOST],
        port=data[CONF_PORT],
        base_path=data[CONF_BASE_PATH],
        tls=data[CONF_SSL],
        verify_ssl=data[CONF_VERIFY_SSL],
        ssl_context=ipp_ssl_context(data[CONF_VERIFY_SSL], legacy_tls),
        session=async_get_clientsession(hass),
        request_timeout=REQUEST_TIMEOUT,
    )
    return await ipp.printer()


async def validate_input(hass: HomeAssistant, data: dict) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Data has the keys from DATA_SCHEMA with values provided by the user. A
    printer that rejects the TLS handshake is tried again with the older cipher
    suites of the intermediate profile, but only without certificate
    verification. With it, a forged handshake failure could otherwise make us
    store a weaker profile for a printer that does not need it.
    """
    legacy_tls = False
    try:
        printer = await _async_get_printer(hass, data, legacy_tls)
    except IPPConnectionTLSError as err:
        if data[CONF_VERIFY_SSL] or not _legacy_ciphers_may_help(err.reason):
            raise
        _LOGGER.debug(
            "Printer rejected the TLS handshake (%s), retrying with older cipher"
            " suites",
            err.reason,
        )
        legacy_tls = True
        printer = await _async_get_printer(hass, data, legacy_tls)

    return {
        CONF_SERIAL: printer.info.serial,
        CONF_UUID: printer.info.uuid,
        CONF_LEGACY_TLS: legacy_tls,
    }


# Connection settings a stored entry must share with the validated endpoint
_CONNECTION_KEYS = (CONF_PORT, CONF_BASE_PATH, CONF_SSL, CONF_VERIFY_SSL)


class IPPFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle an IPP config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Set up the instance."""
        self.discovery_info: dict[str, Any] = {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initiated by the user."""
        if user_input is None:
            return self._show_setup_form()

        try:
            info = await validate_input(self.hass, user_input)
        except IPPConnectionUpgradeRequired:
            return self._show_setup_form({"base": "connection_upgrade"})
        except IPPConnectionTLSError as err:
            return self._show_setup_form(
                {"base": _tls_error_key(err, user_input[CONF_VERIFY_SSL])}
            )
        except IPPConnectionError, IPPResponseError:
            _LOGGER.debug("IPP Connection/Response Error", exc_info=True)
            return self._show_setup_form({"base": "cannot_connect"})
        except IPPParseError as err:
            _LOGGER.warning("IPP Parse Error", exc_info=True)
            return self.async_abort(
                reason="parse_error", description_placeholders={"error": str(err)}
            )
        except IPPVersionNotSupportedError:
            return self.async_abort(reason="ipp_version_error")
        except IPPError:
            _LOGGER.debug("IPP Error", exc_info=True)
            return self.async_abort(reason="ipp_error")

        user_input[CONF_LEGACY_TLS] = info[CONF_LEGACY_TLS]
        unique_id = user_input[CONF_UUID] = info[CONF_UUID]

        if not unique_id and info[CONF_SERIAL]:
            _LOGGER.debug(
                "Printer UUID is missing from IPP response. Falling back to IPP serial"
                " number"
            )
            unique_id = info[CONF_SERIAL]
        elif not unique_id:
            _LOGGER.debug("Unable to determine unique id from IPP response")

        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured(
            updates={
                CONF_HOST: user_input[CONF_HOST],
                **self._legacy_tls_update(user_input),
            }
        )

        return self.async_create_entry(title=user_input[CONF_HOST], data=user_input)

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle zeroconf discovery."""
        host = discovery_info.host

        # Avoid probing devices that already have an entry
        self._async_abort_entries_match({CONF_HOST: host})

        port = discovery_info.port
        zctype = discovery_info.type
        name = discovery_info.name.replace(f".{zctype}", "")
        tls = zctype == "_ipps._tcp.local."
        base_path = discovery_info.properties.get("rp", "ipp/print")
        unique_id = discovery_info.properties.get("UUID")

        self.discovery_info.update(
            {
                CONF_HOST: host,
                CONF_PORT: port,
                CONF_SSL: tls,
                CONF_VERIFY_SSL: False,
                CONF_BASE_PATH: f"/{base_path}",
                CONF_NAME: name,
                CONF_UUID: unique_id,
            }
        )

        if unique_id:
            # If we already have the unique id, try to set it now
            # so we can avoid probing the device if its already
            # configured or ignored
            await self._async_set_unique_id_and_abort_if_already_configured(unique_id)

        self.context.update({"title_placeholders": {"name": name}})

        try:
            info = await validate_input(self.hass, self.discovery_info)
        except IPPConnectionUpgradeRequired:
            return self.async_abort(reason="connection_upgrade")
        except IPPConnectionTLSError as err:
            return self.async_abort(reason=_tls_error_key(err))
        except IPPConnectionError, IPPResponseError:
            _LOGGER.debug("IPP Connection/Response Error", exc_info=True)
            return self.async_abort(reason="cannot_connect")
        except IPPParseError as err:
            _LOGGER.warning("IPP Parse Error", exc_info=True)
            return self.async_abort(
                reason="parse_error", description_placeholders={"error": str(err)}
            )
        except IPPVersionNotSupportedError:
            return self.async_abort(reason="ipp_version_error")
        except IPPError:
            _LOGGER.debug("IPP Error", exc_info=True)
            return self.async_abort(reason="ipp_error")

        self.discovery_info[CONF_LEGACY_TLS] = info[CONF_LEGACY_TLS]

        if not unique_id and info[CONF_UUID]:
            _LOGGER.debug(
                "Printer UUID is missing from discovery info. Falling back to IPP UUID"
            )
            unique_id = self.discovery_info[CONF_UUID] = info[CONF_UUID]
        elif not unique_id and info[CONF_SERIAL]:
            _LOGGER.debug(
                "Printer UUID is missing from discovery info and IPP response. Falling"
                " back to IPP serial number"
            )
            unique_id = info[CONF_SERIAL]
        elif not unique_id:
            _LOGGER.debug(
                "Unable to determine unique id from discovery info and IPP response"
            )

        if unique_id and self.unique_id != unique_id:
            await self._async_set_unique_id_and_abort_if_already_configured(unique_id)

        await self._async_handle_discovery_without_unique_id()
        return await self.async_step_zeroconf_confirm()

    async def _async_set_unique_id_and_abort_if_already_configured(
        self, unique_id: str
    ) -> None:
        """Set the unique ID and abort if already configured."""
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured(
            updates={
                CONF_HOST: self.discovery_info[CONF_HOST],
                CONF_NAME: self.discovery_info[CONF_NAME],
                **self._legacy_tls_update(self.discovery_info),
            },
        )

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a confirmation flow initiated by zeroconf."""
        if user_input is None:
            return self.async_show_form(
                step_id="zeroconf_confirm",
                description_placeholders={"name": self.discovery_info[CONF_NAME]},
                errors={},
            )

        return self.async_create_entry(
            title=self.discovery_info[CONF_NAME],
            data=self.discovery_info,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of an IPP printer."""
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except IPPConnectionUpgradeRequired:
                errors["base"] = "connection_upgrade"
            except IPPConnectionTLSError as err:
                errors["base"] = _tls_error_key(err, user_input[CONF_VERIFY_SSL])
            except IPPConnectionError, IPPResponseError:
                _LOGGER.debug("IPP Connection/Response Error", exc_info=True)
                errors["base"] = "cannot_connect"
            except IPPVersionNotSupportedError:
                errors["base"] = "ipp_version_error"
            except IPPError:
                _LOGGER.debug("IPP Error", exc_info=True)
                errors["base"] = "ipp_error"
            else:
                if not self._is_same_printer(reconfigure_entry, info):
                    return self.async_abort(reason="different_device")
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates={
                        **user_input,
                        CONF_UUID: info[CONF_UUID],
                        CONF_LEGACY_TLS: info[CONF_LEGACY_TLS],
                    },
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA, user_input or reconfigure_entry.data
            ),
            errors=errors,
        )

    def _legacy_tls_update(self, data: dict[str, Any]) -> dict[str, bool]:
        """Return the update that keeps a configured printer reachable.

        Only applies to an entry with the connection settings that were
        validated, and only ever turns the older cipher suites on.
        """
        if not data.get(CONF_LEGACY_TLS) or self.unique_id is None:
            return {}
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, self.unique_id
        )
        if entry is None or any(
            entry.data.get(key) != data[key] for key in _CONNECTION_KEYS
        ):
            return {}
        return {CONF_LEGACY_TLS: True}

    def _is_same_printer(self, entry: IPPConfigEntry, info: dict[str, Any]) -> bool:
        """Return whether the printer info belongs to the config entry."""
        if entry.unique_id == (info[CONF_UUID] or info[CONF_SERIAL]):
            return True
        # A UUID advertised over zeroconf is not always in the IPP response,
        # so fall back to the serial number recorded on the device.
        return bool(info[CONF_SERIAL]) and any(
            device.serial_number == info[CONF_SERIAL]
            for device in dr.async_entries_for_config_entry(
                dr.async_get(self.hass), entry.entry_id
            )
        )

    def _show_setup_form(self, errors: dict | None = None) -> ConfigFlowResult:
        """Show the setup form to the user."""
        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors=errors or {},
        )
