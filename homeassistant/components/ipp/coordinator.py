"""Coordinator for The Internet Printing Protocol (IPP) integration."""

from datetime import timedelta
import logging
from ssl import SSLContext
from typing import override

from pyipp import IPP, IPPConnectionError, IPPError, Printer as IPPPrinter

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util.ssl import (
    SSL_ALPN_HTTP11,
    SSLCipherList,
    client_context,
    client_context_no_verify,
)

from .const import CONF_BASE_PATH, CONF_LEGACY_TLS, DOMAIN, REQUEST_TIMEOUT

SCAN_INTERVAL = timedelta(seconds=60)

_LOGGER = logging.getLogger(__name__)

type IPPConfigEntry = ConfigEntry[IPPDataUpdateCoordinator]


def ipp_ssl_context(verify_ssl: bool, legacy_tls: bool) -> SSLContext | None:
    """Return the SSL context for talking to a printer over IPPS.

    Some printers only offer TLS_RSA_* cipher suites, which Python's default
    client context leaves out. For those, use the intermediate profile, which
    lists ECDHE suites first and the TLS_RSA_* suites after them. Other
    printers keep the default context, so a printer that prefers static RSA
    keeps forward secrecy.
    """
    if not legacy_tls:
        return None
    if verify_ssl:
        return client_context(SSLCipherList.INTERMEDIATE, SSL_ALPN_HTTP11)
    return client_context_no_verify(SSLCipherList.INTERMEDIATE, SSL_ALPN_HTTP11)


class IPPDataUpdateCoordinator(DataUpdateCoordinator[IPPPrinter]):
    """Class to manage fetching IPP data from single endpoint."""

    config_entry: IPPConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: IPPConfigEntry) -> None:
        """Initialize global IPP data updater."""
        self.device_id = config_entry.unique_id or config_entry.entry_id
        self.ipp = IPP(
            host=config_entry.data[CONF_HOST],
            port=config_entry.data[CONF_PORT],
            base_path=config_entry.data[CONF_BASE_PATH],
            tls=config_entry.data[CONF_SSL],
            verify_ssl=config_entry.data[CONF_VERIFY_SSL],
            ssl_context=ipp_ssl_context(
                config_entry.data[CONF_VERIFY_SSL],
                config_entry.data.get(CONF_LEGACY_TLS, False),
            ),
            session=async_get_clientsession(hass, config_entry.data[CONF_VERIFY_SSL]),
            request_timeout=REQUEST_TIMEOUT,
        )

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> IPPPrinter:
        """Fetch data from IPP."""
        try:
            return await self.ipp.printer()
        except IPPConnectionError as error:
            # The printer could not be reached, e.g. because it is switched
            # off or in standby. This is expected often enough on a home
            # network that it is only logged at info level.
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from error
        except IPPError as error:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_response",
            ) from error
