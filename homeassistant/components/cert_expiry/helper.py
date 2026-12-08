"""Helper functions for the Cert Expiry platform."""

import asyncio
import datetime as dt
from functools import cache
import logging
import socket
import ssl
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.ssl import create_client_context, get_default_context

from .const import TIMEOUT
from .errors import (
    ConnectionFailed,
    ConnectionRefused,
    ConnectionReset,
    ConnectionTimeout,
    ResolveFailed,
    ValidationFailure,
)

_LOGGER = logging.getLogger(__name__)

# Fallback for devices (printers, NAS, embedded web servers) that only offer
# TLS 1.2 with static-RSA key exchange, which recent OpenSSL no longer enables
# by default. Certificate verification stays fully enabled; only the cipher
# list is widened, and only after a normal handshake has failed. This
# integration reads nothing but the certificate's expiry date.
_LEGACY_RSA_CIPHERS = "DEFAULT:AES256-GCM-SHA384:AES128-GCM-SHA256"


@cache
def _get_legacy_rsa_context() -> ssl.SSLContext:
    """Return a client context that also allows static-RSA cipher suites.

    Creating an SSL context loads CA certificates, which is blocking I/O, so
    this must be called in the executor. The context is cached and reused.
    """
    context = create_client_context()
    context.set_ciphers(_LEGACY_RSA_CIPHERS)
    return context


async def _async_fetch_cert(
    hass: HomeAssistant,
    host: str,
    port: int,
    context: ssl.SSLContext,
) -> dict[str, Any]:
    """Connect with the given SSL context and return the peer certificate."""
    async with asyncio.timeout(TIMEOUT):
        transport, _ = await hass.loop.create_connection(
            asyncio.Protocol,
            host,
            port,
            ssl=context,
            happy_eyeballs_delay=0.25,
            server_hostname=host,
        )
    try:
        return transport.get_extra_info("peercert")  # type: ignore[no-any-return]
    finally:
        transport.close()


async def async_get_cert(
    hass: HomeAssistant,
    host: str,
    port: int,
) -> dict[str, Any]:
    """Get the certificate for the host and port combination."""
    try:
        return await _async_fetch_cert(hass, host, port, get_default_context())
    except ssl.SSLCertVerificationError:
        # A trust problem, not a cipher problem: retrying cannot help.
        raise
    except ssl.SSLError as err:
        _LOGGER.debug(
            "TLS handshake with %s:%s failed (%s), retrying with static-RSA ciphers",
            host,
            port,
            err,
        )
        context = await hass.async_add_executor_job(_get_legacy_rsa_context)
        return await _async_fetch_cert(hass, host, port, context)


async def get_cert_expiry_timestamp(
    hass: HomeAssistant,
    hostname: str,
    port: int,
) -> dt.datetime:
    """Return the certificate's expiration timestamp."""
    try:
        cert = await async_get_cert(hass, hostname, port)
    except socket.gaierror as err:
        raise ResolveFailed(f"Cannot resolve hostname: {hostname}") from err
    except TimeoutError as err:
        raise ConnectionTimeout(
            f"Connection timeout with server: {hostname}:{port}"
        ) from err
    except ConnectionRefusedError as err:
        raise ConnectionRefused(
            f"Connection refused by server: {hostname}:{port}"
        ) from err
    except ConnectionResetError as err:
        raise ConnectionReset(f"Connection reset by server: {hostname}:{port}") from err
    except ssl.CertificateError as err:
        raise ValidationFailure(err.verify_message) from err
    except ssl.SSLError as err:
        raise ValidationFailure(err.args[0]) from err
    except OSError as err:
        raise ConnectionFailed(
            f"Connection failed with server: {hostname}:{port}"
        ) from err

    if not cert or "notAfter" not in cert:
        raise ValidationFailure(
            f"No certificate expiration found for: {hostname}:{port}"
        )

    ts_seconds = ssl.cert_time_to_seconds(cert["notAfter"])
    return dt_util.utc_from_timestamp(ts_seconds)
