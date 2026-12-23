"""Tests for the Mikrotik coordinator."""

from collections.abc import Callable, Iterator
import contextlib
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import socket
import ssl
import threading
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest

from homeassistant.components.mikrotik import coordinator
from homeassistant.components.mikrotik.coordinator import get_api
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.util import dt as dt_util

from . import create_mock_config_entry
from .const import MOCK_DATA

TEST_HOST = "router.example.com"
OTHER_HOST = "other.example.com"
ROUTER_IP = "192.0.2.1"

type Address = tuple[str, int]


@dataclass(frozen=True)
class CertificateAuthority:
    """A throwaway certificate authority for TLS tests."""

    trust_store: Path
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate


def _create_ca(tmp_path: Path, prefix: str) -> CertificateAuthority:
    """Create a certificate authority and return it with a PEM trust store."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MikroTik test CA")])
    now = dt_util.utcnow()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    trust_store = tmp_path / f"{prefix}-ca.pem"
    trust_store.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return CertificateAuthority(trust_store, key, certificate)


def _issue_certificate(
    tmp_path: Path, prefix: str, ca: CertificateAuthority, hostname: str
) -> Path:
    """Issue a certificate for hostname and return a file with its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt_util.utcnow()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
        .issuer_name(ca.certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca.key, hashes.SHA256())
    )
    certificate_file = tmp_path / f"{prefix}.pem"
    certificate_file.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    return certificate_file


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
def test_verify_ssl_accepts_certificate_for_configured_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A certificate from a trusted CA for the configured host is accepted."""
    ca = _create_ca(tmp_path, "trusted")
    certificate_file = _issue_certificate(tmp_path, "router", ca, TEST_HOST)
    wrapper = _wrapper_for_host(TEST_HOST, ca.trust_store, monkeypatch)

    with _tls_server(certificate_file) as address:
        assert _exchange(wrapper, address) == b"ok"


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
    trusted_ca = _create_ca(tmp_path, "trusted")
    router_ca = _create_ca(tmp_path, "router-ca")
    certificate_file = _issue_certificate(
        tmp_path, "router", router_ca, certificate_host
    )
    trust_stores = {
        "trusted": trusted_ca.trust_store,
        "router-ca": router_ca.trust_store,
    }
    wrapper = _wrapper_for_host(entry_host, trust_stores[trust_store], monkeypatch)

    with (
        _tls_server(certificate_file) as address,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        _exchange(wrapper, address)
