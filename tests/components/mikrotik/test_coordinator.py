"""Tests for the Mikrotik coordinator."""

from collections.abc import Callable, Iterator
import contextlib
from pathlib import Path
import socket
import ssl
import threading
from unittest.mock import patch

import pytest

from homeassistant.components.mikrotik.const import CONF_SSL_CA
from homeassistant.components.mikrotik.coordinator import get_api
from homeassistant.components.mikrotik.errors import InvalidCA
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL

from . import create_mock_config_entry
from .certs import create_certificate_authority, issue_certificate
from .const import MOCK_DATA

TEST_HOST = "router.example.com"
OTHER_HOST = "other.example.com"
ROUTER_IP = "192.0.2.1"

type Address = tuple[str, int]


@contextlib.contextmanager
def _tls_server(certificate_file: Path) -> Iterator[Address]:
    """Serve one TLS connection on localhost and yield its address."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_file)

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def _serve() -> None:
        with contextlib.suppress(OSError):
            connection, _ = server.accept()
            with context.wrap_socket(connection, server_side=True) as tls_socket:
                tls_socket.recv(1)
                tls_socket.sendall(b"ok")

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        yield ("127.0.0.1", server.getsockname()[1])
    finally:
        server.close()
        thread.join(timeout=10)


def _wrapper_for_host(
    host: str, ca_file: Path | None = None, config_dir: Path | None = None
) -> Callable[[socket.socket], ssl.SSLSocket]:
    """Return the SSL wrapper get_api builds for an entry for host."""
    data = {
        **MOCK_DATA,
        CONF_HOST: host,
        CONF_PORT: 8729,
        CONF_VERIFY_SSL: True,
    }
    if ca_file is not None:
        data[CONF_SSL_CA] = ca_file.name if config_dir else str(ca_file)
    entry = create_mock_config_entry(data=data)
    with patch("librouteros.connect") as mock_connect:
        get_api(dict(entry.data), str(config_dir) if config_dir is not None else None)
    return mock_connect.call_args.kwargs["ssl_wrapper"]


def _exchange(
    wrapper: Callable[[socket.socket], ssl.SSLSocket], address: Address
) -> bytes:
    """Open a plain socket to the TLS server and wrap it with the wrapper."""
    with (
        socket.create_connection(address) as plain_socket,
        wrapper(plain_socket) as tls_socket,
    ):
        tls_socket.sendall(b"x")
        return tls_socket.recv(2)


@pytest.mark.usefixtures("socket_enabled")
def test_verify_ssl_accepts_certificate_for_configured_host(tmp_path: Path) -> None:
    """A certificate from a trusted CA for the configured host is accepted."""
    ca = create_certificate_authority(tmp_path, "trusted")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, tmp_path)

    with _tls_server(certificate_file) as address:
        assert _exchange(wrapper, address) == b"ok"


def test_missing_ca_file_raises(tmp_path: Path) -> None:
    """Test an unreadable CA bundle is reported as a CA error."""
    with pytest.raises(InvalidCA):
        _wrapper_for_host(TEST_HOST, tmp_path / "missing.pem", tmp_path)


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.parametrize(
    ("entry_host", "certificate_host", "trust_store"),
    [
        pytest.param(TEST_HOST, TEST_HOST, "trusted", id="untrusted_ca"),
        pytest.param(TEST_HOST, OTHER_HOST, "router-ca", id="hostname_mismatch"),
        pytest.param(ROUTER_IP, TEST_HOST, "router-ca", id="ip_address"),
    ],
)
def test_verify_ssl_rejects_certificate(
    tmp_path: Path,
    entry_host: str,
    certificate_host: str,
    trust_store: str,
) -> None:
    """A certificate that does not authenticate the configured host is rejected."""
    trusted_ca = create_certificate_authority(tmp_path, "trusted")
    router_ca = create_certificate_authority(tmp_path, "router-ca")
    certificate_file = issue_certificate(
        tmp_path, "router", router_ca, certificate_host
    )
    trust_stores = {
        "trusted": trusted_ca.trust_store,
        "router-ca": router_ca.trust_store,
    }
    wrapper = _wrapper_for_host(entry_host, trust_stores[trust_store], tmp_path)

    with (
        _tls_server(certificate_file) as address,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        _exchange(wrapper, address)
