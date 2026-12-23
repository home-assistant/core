"""Tests for the Mikrotik coordinator."""

from collections.abc import Callable
from pathlib import Path
import socket
import ssl
from unittest.mock import patch

import pytest

from homeassistant.components.mikrotik.const import CONF_SSL_CA
from homeassistant.components.mikrotik.coordinator import get_api
from homeassistant.components.mikrotik.errors import InvalidCA
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.util.ssl import create_client_context

from . import create_mock_config_entry
from .certs import create_certificate_authority, exchange, issue_certificate, serve_tls
from .const import MOCK_DATA

TEST_HOST = "router.example.com"
OTHER_HOST = "other.example.com"
ROUTER_IP = "192.0.2.1"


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


@pytest.mark.usefixtures("socket_enabled")
def test_entry_ca_is_not_shared_with_other_entries(tmp_path: Path) -> None:
    """A CA configured on one entry must not trust another entry."""
    ca = create_certificate_authority(tmp_path, "trusted")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)

    with serve_tls(certificate_file) as address:
        wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, tmp_path)
        assert exchange(wrapper, address) == b"ok"

    with serve_tls(certificate_file) as address:
        wrapper = _wrapper_for_host(TEST_HOST)
        with pytest.raises(ssl.SSLCertVerificationError):
            exchange(wrapper, address)


def test_custom_ca_keeps_default_trust(tmp_path: Path) -> None:
    """Adding a custom CA must extend, not replace, the default roots."""
    ca = create_certificate_authority(tmp_path, "trusted")
    context = create_client_context()
    default_roots = len(context.get_ca_certs())
    context.load_verify_locations(cafile=ca.trust_store)

    assert default_roots > 0
    assert len(context.get_ca_certs()) == default_roots + 1


@pytest.mark.usefixtures("socket_enabled")
def test_verify_ssl_accepts_certificate_for_configured_host(tmp_path: Path) -> None:
    """A certificate from a trusted CA for the configured host is accepted."""
    ca = create_certificate_authority(tmp_path, "trusted")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, tmp_path)

    with serve_tls(certificate_file) as address:
        assert exchange(wrapper, address) == b"ok"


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
        serve_tls(certificate_file) as address,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        exchange(wrapper, address)
