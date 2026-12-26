"""Tests for the Mikrotik coordinator."""

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
import socket
import ssl
from unittest.mock import patch

import librouteros
from librouteros.exceptions import ConnectionClosed
import pytest

from homeassistant.components.mikrotik import coordinator
from homeassistant.components.mikrotik.const import CONF_SSL_CA
from homeassistant.components.mikrotik.coordinator import get_api
from homeassistant.components.mikrotik.errors import (
    DefaultTrustStoreError,
    InvalidCA,
    SSLCARequiresSSL,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.util.ssl import create_client_context

from . import create_mock_config_entry
from .certs import (
    create_certificate_authority,
    exchange,
    issue_certificate,
    issue_ip_certificate,
    serve_routeros,
    serve_tls,
)
from .const import MOCK_DATA

TEST_HOST = "router.example.com"
OTHER_HOST = "other.example.com"
ROUTER_IP = "192.0.2.1"
REAL_CONNECT = librouteros.connect


def _wrapper_for_host(
    host: str, ca_file: Path, config_dir: Path
) -> Callable[[socket.socket], ssl.SSLSocket]:
    """Return the SSL wrapper for an entry with a relative CA path."""
    entry = create_mock_config_entry(
        data={
            **MOCK_DATA,
            CONF_HOST: host,
            CONF_PORT: 8729,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: ca_file.name,
        }
    )
    with patch("librouteros.connect") as mock_connect:
        get_api(dict(entry.data), str(config_dir))
    return mock_connect.call_args.kwargs["ssl_wrapper"]


def _wrapper_without_ca(host: str) -> Callable[[socket.socket], ssl.SSLSocket]:
    """Return the SSL wrapper for an entry without a custom CA."""
    entry = create_mock_config_entry(
        data={
            **MOCK_DATA,
            CONF_HOST: host,
            CONF_PORT: 8729,
            CONF_VERIFY_SSL: True,
        }
    )
    with patch("librouteros.connect") as mock_connect:
        get_api(dict(entry.data), "")
    return mock_connect.call_args.kwargs["ssl_wrapper"]


@pytest.mark.usefixtures("socket_enabled")
def test_entry_ca_is_not_shared_with_other_entries(tmp_path: Path) -> None:
    """A CA configured on one entry must not trust another entry."""
    ca = create_certificate_authority(tmp_path, "trusted")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)

    with serve_tls(certificate_file) as address:
        wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, tmp_path)
        assert exchange(wrapper, address) == b"ok"

    with serve_tls(certificate_file) as address:
        wrapper = _wrapper_without_ca(TEST_HOST)
        with pytest.raises(ssl.SSLCertVerificationError):
            exchange(wrapper, address)


def test_custom_ca_keeps_default_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test MikroTik extends, rather than replaces, the default trust roots."""
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    ca = create_certificate_authority(tmp_path, "trusted")
    default_roots = len(create_client_context().get_ca_certs())
    contexts = []
    real_create = create_client_context

    def capture_context() -> ssl.SSLContext:
        context = real_create()
        contexts.append(context)
        return context

    monkeypatch.setattr(coordinator, "create_client_context", capture_context)
    entry = create_mock_config_entry(
        data={
            **MOCK_DATA,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(ca.trust_store),
        }
    )

    with patch("librouteros.connect"):
        get_api(dict(entry.data), str(tmp_path))

    assert len(contexts) == 1
    assert default_roots > 0
    assert len(contexts[0].get_ca_certs()) == default_roots + 1


@pytest.mark.usefixtures("socket_enabled")
def test_get_api_performs_real_routeros_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test a real librouteros login with an IP-SAN certificate."""
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    ca = create_certificate_authority(tmp_path, "ca")
    certificate_file = issue_ip_certificate(tmp_path, "router", ca, "127.0.0.1")

    with serve_routeros(certificate_file) as address:
        data = {
            **MOCK_DATA,
            CONF_HOST: address[0],
            CONF_PORT: address[1],
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(ca.trust_store),
        }
        with patch("librouteros.connect", new=REAL_CONNECT):
            api = get_api(data, str(tmp_path))
            assert api is not None
            with suppress(ConnectionClosed, OSError):
                api.close()


@pytest.mark.usefixtures("socket_enabled")
def test_verify_ssl_accepts_certificate_for_configured_host(tmp_path: Path) -> None:
    """A certificate from a trusted CA for the configured host is accepted."""
    ca = create_certificate_authority(tmp_path, "trusted")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, tmp_path)

    with serve_tls(certificate_file) as address:
        assert exchange(wrapper, address) == b"ok"


def test_relative_ca_requires_config_dir() -> None:
    """Test a relative CA path cannot be resolved without a config directory."""
    with pytest.raises(InvalidCA):
        get_api(
            {
                **MOCK_DATA,
                CONF_HOST: TEST_HOST,
                CONF_PORT: 8729,
                CONF_VERIFY_SSL: True,
                CONF_SSL_CA: "ca.pem",
            },
            None,
        )


def test_invalid_environment_ca_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test an unreadable environment CA bundle is a CA error."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "missing.pem"))
    with pytest.raises(DefaultTrustStoreError):
        _wrapper_without_ca(TEST_HOST)


def test_ca_requires_ssl() -> None:
    """Test a CA bundle without SSL is rejected before connecting."""
    with pytest.raises(SSLCARequiresSSL):
        get_api(
            {
                **MOCK_DATA,
                CONF_VERIFY_SSL: False,
                CONF_SSL_CA: "ca.pem",
            },
            "",
        )


@pytest.mark.parametrize(
    "ca_name", ["missing.pem", "bad\0path"], ids=["missing", "nul"]
)
def test_missing_ca_file_raises(tmp_path: Path, ca_name: str) -> None:
    """Test an unreadable CA bundle is reported as a CA error."""
    with pytest.raises(InvalidCA):
        _wrapper_for_host(TEST_HOST, tmp_path / ca_name, tmp_path)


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
        serve_tls(certificate_file) as address,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        exchange(wrapper, address)
