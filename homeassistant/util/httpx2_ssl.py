"""Certifi-backed default SSL context for httpx2.

httpx2 and httpcore2 build their default SSL contexts with truststore on macOS
and Windows, and from the system CA paths on Linux. Both block the event loop:
truststore reloads the system CA store on every TLS handshake, and the Linux
context reads the CA bundle from disk. This replaces truststore's SSLContext and
httpcore2's default SSL context with one verified against certifi, matching
httpx and the rest of Home Assistant.

The certifi CA data is shared with homeassistant.util.ssl. Unlike that module,
REQUESTS_CA_BUNDLE is not honored here, matching httpx: it only applies to the
SSL contexts Home Assistant creates for its own HTTP client helpers.
"""

from os import environ
import ssl
import sys
from typing import Self

import httpcore2
from httpcore2 import _ssl as httpcore2_ssl
from httpcore2._async import (
    connection as async_connection,
    http_proxy as async_http_proxy,
    socks_proxy as async_socks_proxy,
)
from httpcore2._sync import (
    connection as sync_connection,
    http_proxy as sync_http_proxy,
    socks_proxy as sync_socks_proxy,
)
import truststore

from .ca_certs import certifi_ca_data

# Load once at import, so creating a context in the event loop does not read
# the CA bundle from disk.
certifi_ca_data()


class CertifiSSLContext(ssl.SSLContext):
    """Client SSL context verified against certifi, as httpx used to create."""

    def __new__(cls, protocol: int = ssl.PROTOCOL_TLS_CLIENT) -> Self:
        """Default to a client context, like truststore."""
        return super().__new__(cls, protocol)

    def __init__(self, protocol: int = ssl.PROTOCOL_TLS_CLIENT) -> None:
        """Load the certifi CA certificates."""
        super().__init__()
        self.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
        self.load_verify_locations(cadata=certifi_ca_data())
        # Match ssl.create_default_context(), which httpx used
        if (keylogfile := environ.get("SSLKEYLOGFILE")) and not (
            sys.flags.ignore_environment
        ):
            self.keylog_filename = keylogfile


_httpcore2_default_ssl_context = httpcore2_ssl.default_ssl_context


def _default_ssl_context(*, _trust_env: bool = True) -> ssl.SSLContext:
    """Return the certifi-backed context, unless SSL_CERT_* is set."""
    if _trust_env and (environ.get("SSL_CERT_FILE") or environ.get("SSL_CERT_DIR")):
        return _httpcore2_default_ssl_context(_trust_env=_trust_env)
    return CertifiSSLContext()


def setup_certifi_ssl_context() -> None:
    """Replace the truststore and httpcore2 default SSL contexts with certifi."""
    truststore.SSLContext = CertifiSSLContext  # type: ignore[misc,assignment]
    # httpcore2 modules bind default_ssl_context at import time
    for module in (
        httpcore2,
        httpcore2_ssl,
        async_connection,
        async_http_proxy,
        async_socks_proxy,
        sync_connection,
        sync_http_proxy,
        sync_socks_proxy,
    ):
        module.default_ssl_context = _default_ssl_context  # type: ignore[attr-defined]
