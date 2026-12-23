"""Certificate helpers for MikroTik TLS tests."""

from collections.abc import Callable, Iterator
import contextlib
from dataclasses import dataclass
from datetime import timedelta
import ipaddress
from pathlib import Path
import socket
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from homeassistant.util import dt as dt_util


@dataclass(frozen=True)
class CertificateAuthority:
    """A throwaway certificate authority for TLS tests."""

    trust_store: Path
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate


def create_certificate_authority(tmp_path: Path, prefix: str) -> CertificateAuthority:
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
    tmp_path: Path,
    prefix: str,
    ca: CertificateAuthority,
    hostname: str,
    san: x509.GeneralName,
) -> Path:
    """Issue a certificate with the requested subject alternative name."""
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
        .add_extension(x509.SubjectAlternativeName([san]), critical=False)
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


def issue_certificate(
    tmp_path: Path, prefix: str, ca: CertificateAuthority, hostname: str
) -> Path:
    """Issue a certificate with a DNS subject alternative name."""
    return _issue_certificate(tmp_path, prefix, ca, hostname, x509.DNSName(hostname))


def issue_ip_certificate(
    tmp_path: Path, prefix: str, ca: CertificateAuthority, address: str
) -> Path:
    """Issue a certificate with an IP subject alternative name."""
    return _issue_certificate(
        tmp_path, prefix, ca, address, x509.IPAddress(ipaddress.ip_address(address))
    )


type Address = tuple[str, int]


def _recv_exact(connection: ssl.SSLSocket, length: int) -> bytes:
    """Receive exactly length bytes or report a closed connection."""
    data = bytearray()
    while len(data) < length:
        chunk = connection.recv(length - len(data))
        if not chunk:
            raise EOFError
        data.extend(chunk)
    return bytes(data)


def _read_word(connection: ssl.SSLSocket) -> str | None:
    """Read one RouterOS API word."""
    first = connection.recv(1)
    if not first:
        raise EOFError
    length = first[0]
    if length >= 0xF0:
        length = int.from_bytes(_recv_exact(connection, 4), "big")
    elif length >= 0xE0:
        length = ((length & 0x0F) << 24) | int.from_bytes(
            _recv_exact(connection, 3), "big"
        )
    elif length >= 0xC0:
        length = ((length & 0x1F) << 16) | int.from_bytes(
            _recv_exact(connection, 2), "big"
        )
    elif length >= 0x80:
        length = ((length & 0x3F) << 8) | _recv_exact(connection, 1)[0]
    if length == 0:
        return None
    return _recv_exact(connection, length).decode()


def _read_sentence(connection: ssl.SSLSocket) -> list[str]:
    """Read one complete RouterOS API sentence."""
    words = []
    while (word := _read_word(connection)) is not None:
        words.append(word)
    return words


def _encode_word(word: str) -> bytes:
    """Encode one RouterOS API word."""
    data = word.encode()
    length = len(data)
    if length < 0x80:
        prefix = bytes([length])
    elif length < 0x4000:
        prefix = bytes([0x80 | (length >> 8), length & 0xFF])
    elif length < 0x200000:
        prefix = bytes([0xC0 | (length >> 16), (length >> 8) & 0xFF, length & 0xFF])
    else:
        prefix = bytes(
            [
                0xE0 | (length >> 24),
                (length >> 16) & 0xFF,
                (length >> 8) & 0xFF,
                length & 0xFF,
            ]
        )
    return prefix + data


def _send(connection: ssl.SSLSocket, *words: str) -> None:
    """Send one RouterOS API sentence."""
    connection.sendall(b"".join(_encode_word(word) for word in words) + b"\x00")


def _plain_tls_handler(connection: ssl.SSLSocket) -> None:
    """Handle one plain TLS test connection."""
    connection.settimeout(10)
    connection.recv(1)
    connection.sendall(b"ok")


def _routeros_login_handler(connection: ssl.SSLSocket) -> None:
    """Answer one RouterOS plain login."""
    connection.settimeout(10)
    words = _read_sentence(connection)
    if words and words[0] == "/login":
        _send(connection, "!done")


@contextlib.contextmanager
def _serve_tls(
    certificate_file: Path, handler: Callable[[ssl.SSLSocket], None]
) -> Iterator[Address]:
    """Serve one TLS connection with the requested handler."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_file)

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(0.5)
    stop = threading.Event()

    def _serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with (
                contextlib.suppress(OSError),
                context.wrap_socket(connection, server_side=True) as tls_socket,
            ):
                handler(tls_socket)
            return

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        yield ("127.0.0.1", server.getsockname()[1])
    finally:
        stop.set()
        server.close()
        thread.join(timeout=10)


def serve_tls(certificate_file: Path) -> contextlib.AbstractContextManager[Address]:
    """Serve one plain TLS connection."""
    return _serve_tls(certificate_file, _plain_tls_handler)


def serve_routeros(
    certificate_file: Path,
) -> contextlib.AbstractContextManager[Address]:
    """Serve one TLS connection and answer a RouterOS plain login."""
    return _serve_tls(certificate_file, _routeros_login_handler)


def exchange(
    wrapper: Callable[[socket.socket], ssl.SSLSocket], address: Address
) -> bytes:
    """Open a plain socket to the TLS server and wrap it with the wrapper."""
    with (
        socket.create_connection(address, timeout=10) as plain_socket,
        wrapper(plain_socket) as tls_socket,
    ):
        tls_socket.sendall(b"x")
        return tls_socket.recv(2)
