"""Tests for the Mikrotik coordinator."""

from collections.abc import Callable
from pathlib import Path
import socket
import ssl
from unittest.mock import patch

import pytest

from homeassistant.components.mikrotik import coordinator
from homeassistant.components.mikrotik.coordinator import get_api
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL

from . import create_mock_config_entry
from .const import MOCK_DATA
from .tls import create_certificate_authority, exchange, issue_certificate, serve_tls

TEST_HOST = "router.example.com"
OTHER_HOST = "other.example.com"
ROUTER_IP = "192.0.2.1"


def _wrapper_for_host(
    host: str, trust_store: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[socket.socket], ssl.SSLSocket]:
    """Return the SSL wrapper get_api builds for an entry for host."""
    context = ssl.create_default_context(cafile=str(trust_store))
    monkeypatch.setattr(coordinator, "client_context", lambda: context)
    entry = create_mock_config_entry(
        data={
            **MOCK_DATA,
            CONF_HOST: host,
            CONF_PORT: 8729,
            CONF_VERIFY_SSL: True,
        }
    )
    with patch("librouteros.connect") as mock_connect:
        get_api(dict(entry.data))
    return mock_connect.call_args.kwargs["ssl_wrapper"]


@pytest.mark.usefixtures("socket_enabled")
def test_verify_ssl_accepts_certificate_for_configured_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A certificate from a trusted CA for the configured host is accepted."""
    ca = create_certificate_authority(tmp_path, "trusted")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, monkeypatch)

    with serve_tls(certificate_file) as address:
        assert exchange(wrapper, address) == b"ok"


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
    monkeypatch: pytest.MonkeyPatch,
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
    wrapper = _wrapper_for_host(entry_host, trust_stores[trust_store], monkeypatch)

    with (
        serve_tls(certificate_file) as address,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        exchange(wrapper, address)
