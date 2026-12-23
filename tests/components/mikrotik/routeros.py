"""Minimal RouterOS API server for login tests."""

from collections.abc import Iterator
import contextlib
from pathlib import Path
import socket
import ssl
import threading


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


@contextlib.contextmanager
def serve_routeros(certificate_file: Path) -> Iterator[int]:
    """Serve one TLS connection and answer the RouterOS plain login."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_file)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.5)
    stop = threading.Event()

    def _serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                with context.wrap_socket(connection, server_side=True) as tls_socket:
                    tls_socket.settimeout(10)
                    words = _read_sentence(tls_socket)
                    if words and words[0] == "/login":
                        _send(tls_socket, "!done")
                        return
            except OSError, EOFError:
                return

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)
        if thread.is_alive():
            raise RuntimeError("RouterOS test server did not stop")
