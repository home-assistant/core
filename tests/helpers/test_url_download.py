"""Test the URL download helper."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta
import errno
import hashlib
import io
import logging
import os
from pathlib import Path
import ssl
import threading
from typing import Any
from unittest.mock import MagicMock, _Call, call, patch

from aiohttp import DummyCookieJar, encode_basic_auth, hdrs, web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from homeassistant import config_entries
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import url_download
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.url_download import (
    DownloadAuth,
    DownloadCertificateError,
    DownloadConnectionError,
    DownloadContentTypeError,
    DownloadError,
    DownloadHttpError,
    DownloadOptions,
    DownloadRequestInvalidError,
    DownloadTargetNotAllowedError,
    DownloadTimeoutError,
    DownloadTooLargeError,
    DownloadTooManyRedirectsError,
    DownloadUrlInvalidError,
    UrlNotAllowedError,
    add_file_extension,
    async_download_url,
    async_download_url_to_file,
)
from homeassistant.util import dt as dt_util

BODY = b"hello world"
USERNAME = "user"
PASSWORD = "secret"
TOKEN = "token123"
REALM = "test"
NONCE = "abcdef"

pytestmark = pytest.mark.usefixtures("socket_enabled")


def _md5(value: str) -> str:
    return hashlib.md5(value.encode()).hexdigest()


async def _file(request: web.Request) -> web.Response:
    return web.Response(body=BODY, content_type="text/plain")


async def _redirect(request: web.Request) -> web.Response:
    return web.Response(status=302, headers={hdrs.LOCATION: request.query["to"]})


async def _loop(request: web.Request) -> web.Response:
    raise web.HTTPFound("/loop")


async def _status(request: web.Request) -> web.Response:
    return web.Response(status=int(request.match_info["status"]))


async def _big(request: web.Request) -> web.Response:
    return web.Response(body=b"x" * int(request.query["size"]))


async def _stream(request: web.Request) -> web.StreamResponse:
    """Send a body without Content-Length."""
    response = web.StreamResponse()
    response.enable_chunked_encoding()
    await response.prepare(request)
    for _ in range(int(request.query["chunks"])):
        await response.write(b"x" * 1000)
    await response.write_eof()
    return response


async def _slow(request: web.Request) -> web.Response:
    await asyncio.sleep(1)
    return web.Response(body=BODY)


async def _headers(request: web.Request) -> web.Response:
    """Return the request headers as JSON."""
    return web.json_response(dict(request.headers))


async def _basic(request: web.Request) -> web.Response:
    if request.headers.get(hdrs.AUTHORIZATION) != encode_basic_auth(USERNAME, PASSWORD):
        return web.Response(status=401)
    return web.Response(body=BODY)


async def _digest(request: web.Request) -> web.Response:
    """Check digest auth with MD5 and qop auth."""
    authorization = request.headers.get(hdrs.AUTHORIZATION, "")
    if not authorization.startswith("Digest "):
        return web.Response(
            status=401,
            headers={
                hdrs.WWW_AUTHENTICATE: (
                    f'Digest realm="{REALM}", nonce="{NONCE}", qop="auth"'
                )
            },
        )
    params = dict(part.strip().split("=", 1) for part in authorization[7:].split(","))
    params = {key: value.strip('"') for key, value in params.items()}
    ha1 = _md5(f"{USERNAME}:{REALM}:{PASSWORD}")
    ha2 = _md5(f"GET:{params['uri']}")
    expected = _md5(
        f"{ha1}:{NONCE}:{params['nc']}:{params['cnonce']}:{params['qop']}:{ha2}"
    )
    if params["response"] != expected:
        return web.Response(status=401)
    return web.Response(body=BODY)


async def _disposition(request: web.Request) -> web.Response:
    return web.Response(
        body=BODY, headers={hdrs.CONTENT_DISPOSITION: request.query["value"]}
    )


async def _typed(request: web.Request) -> web.Response:
    headers = {}
    if "disposition" in request.query:
        headers[hdrs.CONTENT_DISPOSITION] = request.query["disposition"]
    return web.Response(body=BODY, headers=headers, content_type=request.query["type"])


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/file", _file)
    app.router.add_get("/files/{name}", _file)
    app.router.add_get("/files/", _file)
    app.router.add_get("/redirect", _redirect)
    app.router.add_get("/loop", _loop)
    app.router.add_get("/status/{status}", _status)
    app.router.add_get("/big", _big)
    app.router.add_get("/stream", _stream)
    app.router.add_get("/slow", _slow)
    app.router.add_get("/headers", _headers)
    app.router.add_get("/basic", _basic)
    app.router.add_get("/digest", _digest)
    app.router.add_get("/disposition", _disposition)
    app.router.add_get("/typed/{name}", _typed)
    app.router.add_get("/typed/", _typed)
    return app


@pytest.fixture(autouse=True)
def allow_tmp_path(hass: HomeAssistant, tmp_path: Path) -> None:
    """Allow downloads to the temporary test folder."""
    hass.config.allowlist_external_dirs = {str(tmp_path.resolve())}


@pytest.fixture
async def server(hass: HomeAssistant) -> AsyncGenerator[TestServer]:
    """Start a test server and allow downloads from it."""
    test_server = TestServer(_make_app())
    await test_server.start_server()
    hass.config.allowlist_external_urls = {_url(test_server, "/")}
    yield test_server
    await test_server.close()


@pytest.fixture
async def other_server() -> AsyncGenerator[TestServer]:
    """Start a test server on another origin."""
    test_server = TestServer(_make_app())
    await test_server.start_server()
    yield test_server
    await test_server.close()


@pytest.fixture
async def tls_server(hass: HomeAssistant, tmp_path: Path) -> AsyncGenerator[TestServer]:
    """Start a test server with a self-signed certificate and allow it."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt_util.utcnow()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_file = tmp_path / "cert.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file = tmp_path / "key.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert_file, key_file)
    loop = asyncio.get_running_loop()
    exception_handler = loop.get_exception_handler()
    assert exception_handler is not None

    def ignore_handshake_errors(
        loop: asyncio.AbstractEventLoop, context: dict[str, Any]
    ) -> None:
        # The server sees a failed handshake when the client rejects the certificate
        if context.get(
            "message"
        ) == "Error on transport creation for incoming connection" and isinstance(
            context.get("exception"), ConnectionResetError
        ):
            return
        exception_handler(loop, context)

    loop.set_exception_handler(ignore_handshake_errors)
    test_server = TestServer(_make_app())
    await test_server.start_server(ssl=context)
    hass.config.allowlist_external_urls = {_url(test_server, "/")}
    yield test_server
    await test_server.close()
    loop.set_exception_handler(exception_handler)


def _url(server: TestServer, path: str) -> str:
    return str(server.make_url(path))


async def test_download(hass: HomeAssistant, server: TestServer) -> None:
    """Test downloading an allowed URL."""
    result = await async_download_url(hass, _url(server, "/file"))

    assert result.content == BODY
    assert result.size == len(BODY)
    assert result.content_type == "text/plain"
    assert result.url == _url(server, "/file")
    assert result.filename == "file"


async def test_untrusted_certificate(
    hass: HomeAssistant, tls_server: TestServer
) -> None:
    """Test that a certificate that can't be verified gives its own error."""
    with pytest.raises(DownloadCertificateError) as exc_info:
        await async_download_url(hass, _url(tls_server, "/file"))

    assert exc_info.value.translation_key == "download_certificate_error"
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__


async def test_untrusted_certificate_no_verify(
    hass: HomeAssistant, tls_server: TestServer
) -> None:
    """Test that a certificate isn't checked when verify_ssl is off."""
    result = await async_download_url(
        hass, _url(tls_server, "/file"), DownloadOptions(verify_ssl=False)
    )

    assert result.content == BODY


async def test_url_not_allowed(hass: HomeAssistant, server: TestServer) -> None:
    """Test that a URL that isn't allowlisted is rejected."""
    hass.config.allowlist_external_urls = set()

    with pytest.raises(UrlNotAllowedError) as exc_info:
        await async_download_url(hass, _url(server, "/file?token=abc"))

    assert exc_info.value.translation_key == "download_url_not_allowed"
    assert exc_info.value.translation_placeholders == {
        "origin": str(server.make_url("/").origin())
    }


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/allowed/..%2Fprivate", id="encoded_slash"),
        pytest.param("/allowed/..%5Cprivate", id="encoded_backslash"),
        pytest.param("/allowed/.%2Fprivate", id="dot"),
        pytest.param("/allowed/%252e%252e%252fprivate", id="double_encoded"),
        pytest.param("/allowed/..;/private", id="path_parameter"),
        pytest.param(f"/allowed/%{'25' * 10}41", id="deeply_encoded"),
    ],
)
async def test_url_dot_segment_not_allowed(
    hass: HomeAssistant, server: TestServer, path: str
) -> None:
    """Test that an encoded dot segment can't leave an allowlisted path prefix."""
    hass.config.allowlist_external_urls = {_url(server, "/allowed/")}
    url = f"{server.make_url('/').origin()}{path}"

    with pytest.raises(UrlNotAllowedError):
        await async_download_url(hass, url)


async def test_redirect_dot_segment_not_allowed(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a redirect to an encoded dot segment is rejected."""
    target = f"{server.make_url('/').origin()}/file/..%2Fprivate"

    with pytest.raises(UrlNotAllowedError):
        await async_download_url(
            hass, str(server.make_url("/redirect").with_query(to=target))
        )


async def test_url_credentials(hass: HomeAssistant, server: TestServer) -> None:
    """Test credentials in an allowlisted URL, hidden in the result."""
    url = server.make_url("/basic").with_user(USERNAME).with_password(PASSWORD)

    result = await async_download_url(hass, str(url))

    assert result.content == BODY
    assert result.url == _url(server, "/basic")


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("ftp://127.0.0.1/file", id="ftp"),
        pytest.param("file:///etc/passwd", id="file"),
        pytest.param("/file", id="relative"),
        pytest.param("http://[invalid/", id="invalid"),
    ],
)
async def test_invalid_url(hass: HomeAssistant, url: str) -> None:
    """Test that only absolute http and https URLs are downloaded."""
    with pytest.raises(DownloadUrlInvalidError):
        await async_download_url(hass, url)


async def test_invalid_url_error_not_chained(hass: HomeAssistant) -> None:
    """Test that the parser error, which can hold credentials, isn't chained."""
    with pytest.raises(DownloadUrlInvalidError) as exc_info:
        await async_download_url(hass, f"http://user:{PASSWORD}@[invalid/")

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__


async def test_redirect_allowed(hass: HomeAssistant, server: TestServer) -> None:
    """Test following a redirect to an allowed URL."""
    target = _url(server, "/file")

    result = await async_download_url(
        hass, str(server.make_url("/redirect").with_query(to=target))
    )

    assert result.content == BODY
    assert result.url == target


async def test_redirect_relative(hass: HomeAssistant, server: TestServer) -> None:
    """Test following a relative redirect."""
    result = await async_download_url(
        hass, str(server.make_url("/redirect").with_query(to="/file"))
    )

    assert result.content == BODY
    assert result.url == _url(server, "/file")


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("/file", id="relative"),
        pytest.param("{other}/file", id="other_origin"),
    ],
)
async def test_redirect_not_allowed(
    hass: HomeAssistant, server: TestServer, other_server: TestServer, target: str
) -> None:
    """Test that every redirect target is checked against the allowlist."""
    hass.config.allowlist_external_urls = {_url(server, "/redirect")}
    target = target.format(other=str(other_server.make_url("/").origin()))

    with pytest.raises(UrlNotAllowedError):
        await async_download_url(
            hass, str(server.make_url("/redirect").with_query(to=target))
        )


async def test_warn_only_allowed(hass: HomeAssistant, server: TestServer) -> None:
    """Test that warn-only reports nothing for allowlisted URLs."""
    result = await async_download_url(
        hass,
        str(server.make_url("/redirect").with_query(to="/file")),
        DownloadOptions(allowlist_warn_only=True),
    )

    assert result.content == BODY
    assert result.not_allowed_origins == ()


async def test_allowed_reports_no_origins(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a download without warn-only reports no origins."""
    result = await async_download_url(hass, _url(server, "/file"))

    assert result.not_allowed_origins == ()


async def test_warn_only_url_not_allowed(
    hass: HomeAssistant, server: TestServer, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that warn-only downloads a URL that isn't allowlisted and reports it."""
    hass.config.allowlist_external_urls = set()
    origin = str(server.make_url("/").origin())

    with caplog.at_level(logging.DEBUG, logger=url_download.__name__):
        result = await async_download_url(
            hass,
            _url(server, "/file?token=abc"),
            DownloadOptions(allowlist_warn_only=True),
        )

    assert result.content == BODY
    assert result.not_allowed_origins == (f"{origin}/",)
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == url_download.__name__
    ]
    assert f"Downloading from {origin}, which is not in allowlist_external_urls" in (
        messages
    )
    assert not any("token" in message for message in messages)


@pytest.mark.parametrize(
    ("allowed", "target", "expected"),
    [
        pytest.param("{server}/redirect", "{other}/file", ("{other}",), id="other"),
        pytest.param("{server}/redirect", "/file", ("{server}",), id="relative"),
        pytest.param(None, "/file", ("{server}",), id="same_origin_twice"),
        pytest.param(
            None, "{other}/file", ("{server}", "{other}"), id="both_not_allowed"
        ),
    ],
)
async def test_warn_only_redirect_not_allowed(
    hass: HomeAssistant,
    server: TestServer,
    other_server: TestServer,
    allowed: str | None,
    target: str,
    expected: tuple[str, ...],
) -> None:
    """Test that warn-only follows redirects that aren't allowlisted and reports them."""
    origins = {
        "server": str(server.make_url("/").origin()),
        "other": str(other_server.make_url("/").origin()),
    }
    hass.config.allowlist_external_urls = (
        set() if allowed is None else {allowed.format(**origins)}
    )

    result = await async_download_url(
        hass,
        str(server.make_url("/redirect").with_query(to=target.format(**origins))),
        DownloadOptions(allowlist_warn_only=True),
    )

    assert result.content == BODY
    assert result.not_allowed_origins == tuple(
        f"{origin.format(**origins)}/" for origin in expected
    )


async def test_warn_only_dot_segment_not_allowed(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that warn-only still rejects an encoded dot segment."""
    hass.config.allowlist_external_urls = set()
    url = f"{server.make_url('/').origin()}/file/..%2Fprivate"

    with pytest.raises(UrlNotAllowedError):
        await async_download_url(hass, url, DownloadOptions(allowlist_warn_only=True))


async def test_warn_only_to_file(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that the to-file variant reports origins that aren't allowlisted."""
    hass.config.allowlist_external_urls = set()
    target = tmp_path / "download.txt"

    async with async_download_url_to_file(
        hass,
        _url(server, "/file"),
        DownloadOptions(allowlist_warn_only=True),
        target=target,
    ) as download:
        assert download.not_allowed_origins == (_url(server, "/"),)

    assert target.read_bytes() == BODY


async def test_redirect_invalid_scheme(hass: HomeAssistant, server: TestServer) -> None:
    """Test that a redirect to a scheme other than http or https fails."""
    with pytest.raises(DownloadHttpError):
        await async_download_url(
            hass, str(server.make_url("/redirect").with_query(to="ftp://host/file"))
        )


async def test_redirect_invalid_location(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a redirect to a Location that can't be parsed fails."""
    with pytest.raises(DownloadHttpError) as exc_info:
        await async_download_url(
            hass, str(server.make_url("/redirect").with_query(to="http://[invalid"))
        )

    assert exc_info.value.status == 302
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__


async def test_too_many_redirects(hass: HomeAssistant, server: TestServer) -> None:
    """Test that the number of redirects is limited."""
    with pytest.raises(DownloadTooManyRedirectsError) as exc_info:
        await async_download_url(
            hass, _url(server, "/loop"), DownloadOptions(max_redirects=2)
        )

    assert exc_info.value.translation_placeholders == {
        "origin": str(server.make_url("/").origin()),
        "max_redirects": "2",
    }


async def test_redirect_without_location(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a redirect without a Location header fails."""
    with pytest.raises(DownloadHttpError) as exc_info:
        await async_download_url(hass, _url(server, "/status/302"))

    assert exc_info.value.status == 302


@pytest.mark.parametrize(
    ("path", "max_size"),
    [
        pytest.param("/big?size=1001", 1000, id="content_length"),
        pytest.param("/stream?chunks=3", 2500, id="streamed"),
    ],
)
async def test_too_large(
    hass: HomeAssistant, server: TestServer, path: str, max_size: int
) -> None:
    """Test the size limit with and without Content-Length."""
    with pytest.raises(DownloadTooLargeError) as exc_info:
        await async_download_url(
            hass, _url(server, path), DownloadOptions(max_size=max_size)
        )

    assert exc_info.value.translation_placeholders == {
        "origin": str(server.make_url("/").origin()),
        "max_size": str(max_size),
    }


@pytest.mark.parametrize(
    ("path", "max_size"),
    [
        pytest.param("/big?size=1000", 1000, id="content_length"),
        pytest.param("/stream?chunks=3", 3000, id="streamed"),
    ],
)
async def test_size_at_limit(
    hass: HomeAssistant, server: TestServer, path: str, max_size: int
) -> None:
    """Test that a download of exactly the size limit works."""
    result = await async_download_url(
        hass, _url(server, path), DownloadOptions(max_size=max_size)
    )

    assert result.size == max_size


@pytest.mark.parametrize(
    ("options", "error", "match"),
    [
        pytest.param(DownloadOptions(max_size=0), ValueError, "max_size", id="size_0"),
        pytest.param(
            DownloadOptions(max_size=-1), ValueError, "max_size", id="size_negative"
        ),
        pytest.param(DownloadOptions(timeout=0), ValueError, "timeout", id="timeout"),
        pytest.param(
            DownloadOptions(max_redirects=-1),
            ValueError,
            "max_redirects",
            id="max_redirects",
        ),
        pytest.param(
            DownloadOptions(allowed_content_types="image/"),
            TypeError,
            "allowed_content_types",
            id="content_types_str",
        ),
    ],
)
async def test_invalid_options(
    hass: HomeAssistant,
    server: TestServer,
    options: DownloadOptions,
    error: type[Exception],
    match: str,
) -> None:
    """Test that invalid options are rejected, so the size limit can't be off."""
    with pytest.raises(error, match=match):
        await async_download_url(hass, _url(server, "/file"), options)


async def test_timeout(hass: HomeAssistant, server: TestServer) -> None:
    """Test the total timeout."""
    with pytest.raises(DownloadTimeoutError):
        await async_download_url(
            hass, _url(server, "/slow"), DownloadOptions(timeout=0.05)
        )


async def test_read_timeout_without_total_timeout(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that the read timeout stays on without a total timeout."""
    with (
        patch.object(url_download, "_READ_TIMEOUT", 0.05),
        pytest.raises(DownloadTimeoutError),
    ):
        await async_download_url(
            hass, _url(server, "/slow"), DownloadOptions(timeout=None)
        )


async def test_timeout_reports_redirect_origin(
    hass: HomeAssistant, server: TestServer, other_server: TestServer
) -> None:
    """Test that a timeout after a redirect names the origin of the last hop."""
    hass.config.allowlist_external_urls = {
        _url(server, "/"),
        _url(other_server, "/"),
    }

    with pytest.raises(DownloadTimeoutError) as exc_info:
        await async_download_url(
            hass,
            str(
                server.make_url("/redirect").with_query(to=_url(other_server, "/slow"))
            ),
            DownloadOptions(timeout=0.05),
        )

    assert exc_info.value.translation_placeholders == {
        "origin": str(other_server.make_url("/").origin())
    }


async def test_http_error(hass: HomeAssistant, server: TestServer) -> None:
    """Test an HTTP error status."""
    with pytest.raises(DownloadHttpError) as exc_info:
        await async_download_url(hass, _url(server, "/status/404"))

    assert exc_info.value.status == 404
    assert exc_info.value.translation_placeholders == {
        "origin": str(server.make_url("/").origin()),
        "status": "404",
    }


async def test_connection_error(hass: HomeAssistant) -> None:
    """Test a connection error."""
    hass.config.allowlist_external_urls = {"http://127.0.0.1:1/"}

    with pytest.raises(DownloadConnectionError):
        await async_download_url(hass, "http://127.0.0.1:1/file")


async def test_error_hides_secrets(hass: HomeAssistant, server: TestServer) -> None:
    """Test that errors only show the origin of the URL."""
    url = server.make_url("/status/404").with_user(USERNAME).with_password(PASSWORD)

    with pytest.raises(DownloadError) as exc_info:
        await async_download_url(hass, str(url.with_query(token=TOKEN)))

    placeholders = exc_info.value.translation_placeholders
    assert placeholders is not None
    assert placeholders["origin"] == str(server.make_url("/").origin())


@pytest.mark.parametrize("verify_ssl", [True, False])
async def test_session(
    hass: HomeAssistant, server: TestServer, verify_ssl: bool
) -> None:
    """Test the download session per verify_ssl, created once, without cookies."""
    with patch.object(
        url_download,
        "async_create_clientsession",
        wraps=url_download.async_create_clientsession,
    ) as mock_create_session:
        for _ in range(2):
            await async_download_url(
                hass, _url(server, "/file"), DownloadOptions(verify_ssl=verify_ssl)
            )

    mock_create_session.assert_called_once()
    assert mock_create_session.call_args.args == (hass, verify_ssl)
    assert mock_create_session.call_args.kwargs["auto_cleanup"] is False
    session = hass.data[url_download.DATA_SESSIONS][verify_ssl]
    assert isinstance(session.cookie_jar, DummyCookieJar)
    assert session is not async_get_clientsession(hass, verify_ssl=verify_ssl)


async def test_session_not_bound_to_config_entry(hass: HomeAssistant) -> None:
    """Test that a session created during entry setup isn't closed on unload."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    token = config_entries.current_entry.set(entry)
    try:
        url_download._async_get_session(hass, True)
    finally:
        config_entries.current_entry.reset(token)

    assert not entry._on_unload


async def test_session_closed_on_close(hass: HomeAssistant) -> None:
    """Test that the download session is closed when Home Assistant closes."""
    session = url_download._async_get_session(hass, True)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_CLOSE)
    await hass.async_block_till_done()

    assert session.closed


@pytest.mark.parametrize(
    ("path", "auth"),
    [
        pytest.param(
            "/basic",
            DownloadAuth(method="basic", username=USERNAME, password=PASSWORD),
            id="basic",
        ),
        pytest.param(
            "/digest",
            DownloadAuth(method="digest", username=USERNAME, password=PASSWORD),
            id="digest",
        ),
    ],
)
async def test_auth(
    hass: HomeAssistant, server: TestServer, path: str, auth: DownloadAuth
) -> None:
    """Test basic and digest auth."""
    result = await async_download_url(
        hass, _url(server, path), DownloadOptions(auth=auth)
    )

    assert result.content == BODY


async def test_digest_auth_keeps_session_middlewares(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that digest auth keeps the SSRF redirect check of the session."""
    session = url_download._async_get_session(hass, True)
    auth = DownloadAuth(method="digest", username=USERNAME, password=PASSWORD)

    with patch.object(session, "get", wraps=session.get) as mock_get:
        await async_download_url(
            hass, _url(server, "/digest"), DownloadOptions(auth=auth)
        )

    middlewares = mock_get.call_args.kwargs["middlewares"]
    assert middlewares[:-1] == session._middlewares


@pytest.mark.parametrize(
    ("url", "options"),
    [
        pytest.param(
            "http://user:pw@{host}/file",
            DownloadOptions(auth=DownloadAuth(method="bearer", password=TOKEN)),
            id="url_credentials_and_auth",
        ),
        pytest.param(
            "http://{host}/basic",
            DownloadOptions(
                auth=DownloadAuth(method="basic", username="a:b", password=PASSWORD)
            ),
            id="colon_in_username",
        ),
        pytest.param(
            "http://{host}/headers",
            DownloadOptions(
                auth=DownloadAuth(method="bearer", password=TOKEN),
                headers={"authorization": "Bearer other"},
            ),
            id="auth_and_authorization_header",
        ),
        pytest.param(
            "http://{host}/headers",
            DownloadOptions(headers={"host": "other.example.com"}),
            id="host_header",
        ),
        pytest.param(
            "http://{host}/digest",
            DownloadOptions(
                auth=DownloadAuth(method="digest", username="a:b", password=PASSWORD)
            ),
            id="colon_in_digest_username",
        ),
        pytest.param(
            "http://user:pw@{host}/digest",
            DownloadOptions(
                auth=DownloadAuth(method="digest", username=USERNAME, password=PASSWORD)
            ),
            id="url_credentials_and_digest",
        ),
        pytest.param(
            "http://user:pw@{host}/headers",
            DownloadOptions(headers={"Authorization": "Bearer other"}),
            id="url_credentials_and_authorization_header",
        ),
    ],
)
async def test_request_invalid(
    hass: HomeAssistant, server: TestServer, url: str, options: DownloadOptions
) -> None:
    """Test that credentials aiohttp can't send give a translated error."""
    host = f"{server.host}:{server.port}"

    with pytest.raises(DownloadRequestInvalidError):
        await async_download_url(hass, url.format(host=host), options)


def test_auth_repr_hides_password() -> None:
    """Test that the password isn't in the repr of the options."""
    options = DownloadOptions(
        auth=DownloadAuth(method="bearer", password=TOKEN),
        headers={"X-Api-Key": PASSWORD},
    )

    assert TOKEN not in repr(options)
    assert PASSWORD not in repr(options)


@pytest.mark.parametrize(
    ("url", "same_origin"),
    [
        pytest.param("http://example.com/b", True, id="same"),
        pytest.param("http://example.com:80/b", True, id="explicit_default_port"),
        pytest.param("https://example.com/b", False, id="https_upgrade"),
        pytest.param("https://example.com:8443/b", False, id="https_other_port"),
        pytest.param("http://other.example.com/b", False, id="other_host"),
    ],
)
def test_is_same_origin(url: str, same_origin: bool) -> None:
    """Test which redirect targets get the credentials."""
    origin = URL("http://example.com/a").origin()

    assert url_download._is_same_origin(URL(url), origin) is same_origin


@pytest.mark.parametrize("method", ["basic", "digest"])
def test_auth_needs_username(method: str) -> None:
    """Test that basic and digest auth need a username."""
    with pytest.raises(ValueError, match="needs a username"):
        DownloadAuth(method=method, password=PASSWORD)


async def test_bearer_auth_and_headers(hass: HomeAssistant, server: TestServer) -> None:
    """Test bearer auth and custom headers."""
    result = await async_download_url(
        hass,
        _url(server, "/headers"),
        DownloadOptions(
            auth=DownloadAuth(method="bearer", password=TOKEN),
            headers={"X-Custom": "value"},
        ),
    )

    headers = result.content.decode()
    assert f'"Authorization": "Bearer {TOKEN}"' in headers
    assert '"X-Custom": "value"' in headers


@pytest.mark.parametrize(
    "auth",
    [
        pytest.param(DownloadAuth(method="bearer", password=TOKEN), id="bearer"),
        pytest.param(
            DownloadAuth(method="basic", username=USERNAME, password=TOKEN),
            id="basic",
        ),
    ],
)
async def test_credentials_not_sent_to_other_origin(
    hass: HomeAssistant,
    server: TestServer,
    other_server: TestServer,
    auth: DownloadAuth,
) -> None:
    """Test that auth and headers are only sent to the origin of the first URL."""
    hass.config.allowlist_external_urls = {
        _url(server, "/"),
        _url(other_server, "/"),
    }

    result = await async_download_url(
        hass,
        str(server.make_url("/redirect").with_query(to=_url(other_server, "/headers"))),
        DownloadOptions(
            auth=auth,
            headers={
                "X-Custom": "value",
                "Cookie": "session=abc",
                "Proxy-Authorization": "Basic abc",
            },
        ),
    )

    headers = result.content.decode()
    assert "Authorization" not in headers
    assert "Proxy-Authorization" not in headers
    assert "session=abc" not in headers
    assert "X-Custom" not in headers


@pytest.mark.parametrize(
    "allowed_content_types",
    [
        pytest.param(("text/",), id="type"),
        pytest.param(("image/", "text/plain"), id="exact"),
        pytest.param(("Text/Plain",), id="case"),
    ],
)
async def test_allowed_content_type(
    hass: HomeAssistant, server: TestServer, allowed_content_types: tuple[str, ...]
) -> None:
    """Test downloading an allowed content type."""
    result = await async_download_url(
        hass,
        _url(server, "/file"),
        DownloadOptions(allowed_content_types=allowed_content_types),
    )

    assert result.content == BODY


async def test_content_type_not_allowed(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a content type that isn't allowed is rejected."""
    with pytest.raises(DownloadContentTypeError) as exc_info:
        await async_download_url(
            hass,
            _url(server, "/file"),
            DownloadOptions(allowed_content_types=("image/", "text/plai")),
        )

    assert exc_info.value.translation_placeholders == {
        "origin": str(server.make_url("/").origin()),
        "content_type": "text/plain",
    }


@pytest.mark.parametrize(
    ("path", "filename"),
    [
        pytest.param(
            "/disposition?value=attachment;+filename%3D%22report.pdf%22",
            "report.pdf",
            id="disposition",
        ),
        pytest.param(
            "/disposition?value=attachment;+filename*%3DUTF-8''r%25C3%25A9sum%25C3%25A9.pdf",
            "résumé.pdf",
            id="disposition_encoded",
        ),
        pytest.param(
            "/disposition?value=attachment;+filename%3D%22../../etc/passwd%22",
            "passwd",
            id="disposition_path",
        ),
        pytest.param(
            "/disposition?value=attachment;+filename*%3DUTF-8''..%255C..%255Cboot.ini",
            "boot.ini",
            id="disposition_windows_path",
        ),
        pytest.param(
            "/disposition?value=attachment;+filename%3D%22+report.pdf+%22",
            "report.pdf",
            id="disposition_spaces",
        ),
        pytest.param(
            "/disposition?value=attachment;+filename%3D%22..%22",
            "disposition",
            id="disposition_dots",
        ),
        pytest.param("/files/notes%3Bfinal.pdf", "notes;final.pdf", id="url_path"),
        pytest.param("/files/a%2Fb.txt", "b.txt", id="url_path_encoded_slash"),
        pytest.param("/files/a%5Cb.txt", "b.txt", id="url_path_encoded_backslash"),
        pytest.param("/files/", None, id="no_name"),
    ],
)
async def test_filename(
    hass: HomeAssistant, server: TestServer, path: str, filename: str | None
) -> None:
    """Test the file name from Content-Disposition and the URL path."""
    result = await async_download_url(hass, _url(server, path))

    assert result.filename == filename


@pytest.mark.parametrize(
    ("path", "filename"),
    [
        pytest.param("/typed/photo?type=image/jpeg", "photo.jpg", id="image"),
        pytest.param("/typed/clip?type=video/mp4", "clip.mp4", id="video"),
        pytest.param("/typed/song?type=audio/mpeg", "song.mp3", id="audio"),
        pytest.param("/typed/photo.png?type=image/jpeg", "photo.png", id="extension"),
        pytest.param("/typed/report?type=application/pdf", "report", id="other_type"),
        pytest.param(
            "/typed/photo?type=image/x-unknown", "photo", id="unknown_media_type"
        ),
        pytest.param(
            "/typed/file?type=image/png&disposition=attachment;+filename%3Dchart",
            "chart.png",
            id="disposition",
        ),
        pytest.param("/typed/?type=image/jpeg", None, id="no_name"),
    ],
)
async def test_filename_extension(
    hass: HomeAssistant, server: TestServer, path: str, filename: str | None
) -> None:
    """Test that the extension of a media type is added to a name without one."""
    result = await async_download_url(hass, _url(server, path))

    assert result.filename == filename


async def test_filename_extension_off(hass: HomeAssistant, server: TestServer) -> None:
    """Test that the file name is kept when adding the extension is off."""
    result = await async_download_url(
        hass,
        _url(server, "/typed/photo?type=image/jpeg"),
        DownloadOptions(add_file_extension=False),
    )

    assert result.filename == "photo"


async def test_filename_extension_to_file(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a download to a file gets the extension too."""
    async with async_download_url_to_file(
        hass, _url(server, "/typed/photo?type=image/jpeg")
    ) as download:
        assert download.filename == "photo.jpg"


@pytest.mark.parametrize(
    ("name", "content_type", "expected"),
    [
        ("photo", "image/jpeg", "photo.jpg"),
        ("photo", "IMAGE/PNG", "photo.png"),
        ("photo.gif", "image/png", "photo.gif"),
        ("photo", None, "photo"),
        ("data", "application/octet-stream", "data"),
        ("photo", "image/x-unknown", "photo"),
    ],
)
def test_add_file_extension(name: str, content_type: str | None, expected: str) -> None:
    """Test the extension of a media type added to a name."""
    assert add_file_extension(name, content_type) == expected


async def test_download_to_temp_file(hass: HomeAssistant, server: TestServer) -> None:
    """Test that a temporary file is removed on exit."""
    async with async_download_url_to_file(hass, _url(server, "/file")) as download:
        path = download.path
        assert await hass.async_add_executor_job(path.read_bytes) == BODY
        assert download.size == len(BODY)
        assert download.filename == "file"

    assert not path.exists()


async def test_download_to_temp_file_body_raises(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that a temporary file is removed when the body raises."""
    paths: list[Path] = []

    async def download_and_raise() -> None:
        async with async_download_url_to_file(hass, _url(server, "/file")) as download:
            paths.append(download.path)
            raise RuntimeError

    with pytest.raises(RuntimeError):
        await download_and_raise()

    assert not paths[0].exists()


async def test_download_to_temp_file_fails(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a temporary file is removed when the download fails."""
    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        pytest.raises(DownloadTooLargeError),
    ):
        async with async_download_url_to_file(
            hass, _url(server, "/stream?chunks=3"), DownloadOptions(max_size=2500)
        ):
            pass

    assert not list(tmp_path.iterdir())


async def test_download_to_target(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a target file is kept."""
    target = tmp_path / "download.txt"

    async with async_download_url_to_file(
        hass, _url(server, "/file"), target=target
    ) as download:
        assert download.path == target

    assert await hass.async_add_executor_job(target.read_bytes) == BODY


async def test_download_to_target_fails(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a partly written target is removed when the download fails."""
    target = tmp_path / "download.txt"

    with pytest.raises(DownloadTooLargeError):
        async with async_download_url_to_file(
            hass,
            _url(server, "/stream?chunks=3"),
            DownloadOptions(max_size=2500),
            target=target,
        ):
            pass

    assert not target.exists()


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/stream?chunks=3", id="too_large"),
        pytest.param("/status/404", id="http_error"),
    ],
)
async def test_download_to_existing_target_fails(
    hass: HomeAssistant, server: TestServer, tmp_path: Path, path: str
) -> None:
    """Test that an existing target is kept when the download fails."""
    target = tmp_path / "download.txt"
    target.write_bytes(b"old")

    with pytest.raises(DownloadError):
        async with async_download_url_to_file(
            hass, _url(server, path), DownloadOptions(max_size=2500), target=target
        ):
            pass

    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


async def test_download_to_existing_target(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that an existing target is replaced when the download is complete."""
    target = tmp_path / "download.txt"
    target.write_bytes(b"old")

    async with async_download_url_to_file(
        hass, _url(server, "/file"), target=target
    ) as download:
        assert download.path == target

    assert target.read_bytes() == BODY
    assert list(tmp_path.iterdir()) == [target]


async def test_download_to_file_not_allowed(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that the to-file variant checks the allowlist."""
    hass.config.allowlist_external_urls = set()
    target = tmp_path / "download.txt"

    with pytest.raises(UrlNotAllowedError):
        async with async_download_url_to_file(
            hass, _url(server, "/file"), target=target
        ):
            pass

    assert not target.exists()


async def test_download_to_target_mode(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a new target is created with the umask."""
    umask = os.umask(0)
    os.umask(umask)
    target = tmp_path / "download.txt"

    async with async_download_url_to_file(hass, _url(server, "/file"), target=target):
        pass

    assert target.stat().st_mode & 0o777 == 0o666 & ~umask


async def test_download_to_target_dir_not_found(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test a translated error when the target directory doesn't exist."""
    with pytest.raises(HomeAssistantError) as exc_info:
        async with async_download_url_to_file(
            hass, _url(server, "/file"), target=tmp_path / "missing" / "download.txt"
        ):
            pass

    assert exc_info.value.translation_key == "os_write_dir_not_found"


async def test_temp_dir_not_usable(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test a translated error when no temporary file can be created."""
    with (
        patch.object(
            url_download.tempfile,
            "gettempdir",
            return_value=str(tmp_path / "missing"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass

    assert exc_info.value.translation_key == "os_write_dir_not_found"


async def test_digest_auth_not_sent_to_other_origin(
    hass: HomeAssistant, server: TestServer, other_server: TestServer
) -> None:
    """Test that digest auth isn't answered for another origin."""
    hass.config.allowlist_external_urls = {
        _url(server, "/"),
        _url(other_server, "/"),
    }

    with pytest.raises(DownloadHttpError) as exc_info:
        await async_download_url(
            hass,
            str(
                server.make_url("/redirect").with_query(
                    to=_url(other_server, "/digest")
                )
            ),
            DownloadOptions(
                auth=DownloadAuth(method="digest", username=USERNAME, password=PASSWORD)
            ),
        )

    assert exc_info.value.status == 401


async def test_download_to_target_is_directory(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test a translated error when the target can't be replaced."""
    target = tmp_path / "download"
    target.mkdir()
    (target / "file").touch()

    with pytest.raises(HomeAssistantError) as exc_info:
        async with async_download_url_to_file(
            hass, _url(server, "/file"), target=target
        ):
            pass

    assert exc_info.value.translation_key == "os_write_error"
    assert [path.name for path in tmp_path.iterdir()] == ["download"]


async def test_download_to_file_write_error(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test a translated error when writing fails, and the file is removed."""
    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        patch.object(
            url_download,
            "_write_chunk",
            side_effect=OSError(errno.ENOSPC, "No space left on device"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass

    assert exc_info.value.translation_key == "os_write_no_space"
    assert not list(tmp_path.iterdir())


def test_no_content_type_not_allowed() -> None:
    """Test that a response without a content type doesn't match."""
    assert not url_download._is_allowed_content_type(None, ("text/",))


def test_staging_file_name_taken(tmp_path: Path) -> None:
    """Test that a staging file name that is taken is skipped."""
    (tmp_path / f".ha_download_{'00' * 8}").touch()

    with patch.object(
        url_download.os, "urandom", side_effect=[b"\x00" * 8, b"\x01" * 8]
    ):
        staging = url_download._create_staging_file(tmp_path)
    staging.file.close()

    assert staging.path == tmp_path / f".ha_download_{'01' * 8}"


def test_staging_file_symlink_not_followed(tmp_path: Path) -> None:
    """Test that a symlink at the staging file name is not written through."""
    other = tmp_path / "other"
    other.write_bytes(b"keep")
    (tmp_path / f".ha_download_{'00' * 8}").symlink_to(other)

    with patch.object(
        url_download.os, "urandom", side_effect=[b"\x00" * 8, b"\x01" * 8]
    ):
        staging = url_download._create_staging_file(tmp_path)
    staging.file.close()

    assert staging.path == tmp_path / f".ha_download_{'01' * 8}"
    assert other.read_bytes() == b"keep"


@pytest.mark.parametrize("cancel_count", [1, 2])
async def test_cancel_waits_for_file_job(
    hass: HomeAssistant, server: TestServer, tmp_path: Path, cancel_count: int
) -> None:
    """Test that a cancelled download waits for a running write before cleanup."""
    started = threading.Event()
    release = threading.Event()
    events: list[str] = []
    write_chunk = url_download._write_chunk
    discard_staging_file = url_download._discard_staging_file

    def slow_write(file: io.FileIO, chunk: bytes) -> None:
        started.set()
        release.wait(5)
        write_chunk(file, chunk)
        events.append("written")

    def discard(staging: url_download._StagingFile) -> None:
        events.append("discarded")
        discard_staging_file(staging)

    async def download() -> None:
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass

    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        patch.object(url_download, "_write_chunk", slow_write),
        patch.object(url_download, "_discard_staging_file", discard),
    ):
        task = hass.async_create_task(download())
        assert await hass.async_add_executor_job(started.wait, 5)
        for _ in range(cancel_count):
            task.cancel()
            await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert events == ["written", "discarded"]
    assert not list(tmp_path.iterdir())


async def test_cancel_with_failing_file_job(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a cancellation wins over a write that fails after it."""
    started = threading.Event()
    release = threading.Event()

    def failing_write(file: io.FileIO, chunk: bytes) -> None:
        started.set()
        release.wait(5)
        raise OSError(errno.EIO, "I/O error")

    async def download() -> None:
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass

    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        patch.object(url_download, "_write_chunk", failing_write),
    ):
        task = hass.async_create_task(download())
        assert await hass.async_add_executor_job(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not list(tmp_path.iterdir())


def test_write_chunk_partial_writes() -> None:
    """Test that a chunk is written in full when the file writes less."""
    written: list[bytes] = []

    def write(data: memoryview) -> int:
        written.append(bytes(data[:3]))
        return 3

    file = MagicMock()
    file.write.side_effect = write

    url_download._write_chunk(file, b"abcdefgh")

    assert b"".join(written) == b"abcdefgh"


async def test_staging_file_removed_after_cancel(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test that a staging file created after its caller was cancelled is removed."""
    started = threading.Event()
    release = threading.Event()
    create_staging_file = url_download._create_staging_file

    def slow_create(directory: Path | None) -> url_download._StagingFile:
        started.set()
        release.wait(5)
        return create_staging_file(directory)

    discarded = threading.Event()
    discard_staging_file = url_download._discard_staging_file

    def discard(staging: url_download._StagingFile) -> None:
        discard_staging_file(staging)
        discarded.set()

    with (
        patch.object(url_download, "_create_staging_file", slow_create),
        patch.object(url_download, "_discard_staging_file", discard),
    ):
        task = hass.async_create_task(
            url_download._async_create_staging_file(hass, tmp_path)
        )
        assert await hass.async_add_executor_job(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        assert await hass.async_add_executor_job(discarded.wait, 5)

    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("target_gid", "fchown_error", "expected_mode", "fchown_calls"),
    [
        pytest.param(100, None, 0o640, [], id="same_group"),
        pytest.param(200, None, 0o640, [call(3, -1, 200)], id="group_changed"),
        pytest.param(
            200,
            PermissionError(errno.EPERM, "no"),
            0o600,
            [call(3, -1, 200)],
            id="denied",
        ),
    ],
)
def test_keep_target_group(
    target_gid: int,
    fchown_error: OSError | None,
    expected_mode: int,
    fchown_calls: list[_Call],
) -> None:
    """Test that the staging file gets the group of the target, or no group access."""
    target_stat = MagicMock(st_mode=0o100640, st_gid=target_gid)

    with (
        patch.object(url_download.os, "fstat", return_value=MagicMock(st_gid=100)),
        patch.object(
            url_download.os, "fchown", side_effect=fchown_error
        ) as mock_fchown,
    ):
        mode = url_download._keep_target_group(3, target_stat)

    assert mode == expected_mode
    assert mock_fchown.call_args_list == fchown_calls


async def test_cleanup_error_keeps_download_error(
    hass: HomeAssistant,
    server: TestServer,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a failed cleanup doesn't hide the error of the download."""
    unlink = Path.unlink

    def failing_unlink(path: Path, missing_ok: bool = False) -> None:
        if path.name.startswith(".ha_download_"):
            raise PermissionError(errno.EACCES, "Permission denied")
        unlink(path, missing_ok=missing_ok)

    with (
        patch.object(Path, "unlink", failing_unlink),
        pytest.raises(DownloadHttpError),
    ):
        async with async_download_url_to_file(
            hass, _url(server, "/status/404"), target=tmp_path / "file.txt"
        ):
            pass

    assert "Could not remove the temporary download file" in caplog.text


async def test_cancel_waits_for_temp_file_removal(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a cancelled caller still removes the temporary file."""
    started = threading.Event()
    release = threading.Event()
    remove_file = url_download._remove_file

    def slow_remove(path: Path) -> None:
        started.set()
        release.wait(5)
        remove_file(path)

    async def download() -> None:
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass

    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        patch.object(url_download, "_remove_file", slow_remove),
    ):
        task = hass.async_create_task(download())
        assert await hass.async_add_executor_job(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        try:
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not list(tmp_path.iterdir())


async def test_temp_file_remove_error(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a temporary file that can't be removed after use gives an error."""
    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        patch.object(
            Path, "unlink", side_effect=PermissionError(errno.EACCES, "denied")
        ),
        pytest.raises(HomeAssistantError),
    ):
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass


async def test_temp_file_remove_error_keeps_body_error(
    hass: HomeAssistant,
    server: TestServer,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a failed removal doesn't hide an error raised in the body."""
    with (
        patch.object(url_download.tempfile, "gettempdir", return_value=str(tmp_path)),
        patch.object(
            Path, "unlink", side_effect=PermissionError(errno.EACCES, "denied")
        ),
        pytest.raises(ValueError, match="body error"),
    ):
        async with async_download_url_to_file(hass, _url(server, "/file")):
            raise ValueError("body error")

    assert "Could not remove the temporary download file" in caplog.text


async def test_no_temp_dir(hass: HomeAssistant, server: TestServer) -> None:
    """Test that a missing temporary directory gives a translated error."""
    with (
        patch.object(
            url_download.tempfile,
            "gettempdir",
            side_effect=FileNotFoundError(
                errno.ENOENT, "No usable temporary directory"
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        async with async_download_url_to_file(hass, _url(server, "/file")):
            pass

    assert exc_info.value.translation_key == "download_no_temp_dir"
    assert exc_info.value.translation_placeholders is None


async def test_temp_file_private(hass: HomeAssistant, server: TestServer) -> None:
    """Test that the temporary file can only be read by the owner."""
    async with async_download_url_to_file(hass, _url(server, "/file")) as download:
        assert download.path.stat().st_mode & 0o777 == 0o600


async def test_download_to_existing_target_keeps_mode(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a replaced target keeps its permissions."""
    target = tmp_path / "download.txt"
    target.write_bytes(b"old")
    target.chmod(0o640)

    async with async_download_url_to_file(hass, _url(server, "/file"), target=target):
        pass

    assert target.stat().st_mode & 0o777 == 0o640
    assert target.read_bytes() == BODY


async def test_download_to_link_replaces_link_target(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a target that is a link replaces the file it points to."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    file = allowed / "download.txt"
    file.write_bytes(b"old")
    link = tmp_path / "link.txt"
    link.symlink_to(file)
    hass.config.allowlist_external_dirs = {str(allowed.resolve())}

    async with async_download_url_to_file(
        hass, _url(server, "/file"), target=link
    ) as download:
        assert download.path == file

    assert link.is_symlink()
    assert file.read_bytes() == BODY
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "allowed",
        "link.txt",
    ]
    assert sorted(path.name for path in allowed.iterdir()) == ["download.txt"]


async def test_download_to_dangling_link_replaces_link(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a link to a missing file is replaced, as its folder is checked."""
    outside = tmp_path / "outside"
    outside.mkdir()
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    link = allowed / "download.txt"
    link.symlink_to(outside / "missing.txt")
    hass.config.allowlist_external_dirs = {str(allowed.resolve())}

    async with async_download_url_to_file(
        hass, _url(server, "/file"), target=link
    ) as download:
        assert download.path == link

    assert not link.is_symlink()
    assert link.read_bytes() == BODY
    assert not any(outside.iterdir())


async def test_target_not_allowed(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a target outside allowlist_external_dirs is rejected."""
    hass.config.allowlist_external_dirs = set()
    target = tmp_path / "download.txt"

    with pytest.raises(DownloadTargetNotAllowedError) as exc_info:
        async with async_download_url_to_file(
            hass, _url(server, "/file"), target=target
        ):
            pass

    assert exc_info.value.translation_key == "download_target_not_allowed"
    assert exc_info.value.translation_placeholders == {
        "origin": str(server.make_url("/").origin()),
        "path": str(target),
    }
    assert not any(tmp_path.iterdir())


async def test_allowed_dir_as_target_not_allowed(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that an allowed folder can't be the target, as its parent isn't allowed."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    hass.config.allowlist_external_dirs = {str(allowed.resolve())}

    with pytest.raises(DownloadTargetNotAllowedError):
        async with async_download_url_to_file(
            hass, _url(server, "/file"), target=allowed
        ):
            pass

    assert sorted(path.name for path in tmp_path.iterdir()) == ["allowed"]


async def test_link_target_outside_not_allowed(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a link in an allowed folder to a file outside it is rejected."""
    outside = tmp_path / "outside"
    outside.mkdir()
    file = outside / "download.txt"
    file.write_bytes(b"old")
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    link = allowed / "download.txt"
    link.symlink_to(file)
    hass.config.allowlist_external_dirs = {str(allowed.resolve())}

    with pytest.raises(DownloadTargetNotAllowedError):
        async with async_download_url_to_file(hass, _url(server, "/file"), target=link):
            pass

    assert file.read_bytes() == b"old"
    assert sorted(path.name for path in allowed.iterdir()) == ["download.txt"]


async def test_target_resolve_error(
    hass: HomeAssistant, server: TestServer, tmp_path: Path
) -> None:
    """Test that a target that can't be resolved is rejected."""
    with (
        patch.object(Path, "resolve", side_effect=RuntimeError("Symlink loop")),
        pytest.raises(DownloadTargetNotAllowedError) as exc_info,
    ):
        async with async_download_url_to_file(
            hass, _url(server, "/file"), target=tmp_path / "download.txt"
        ):
            pass

    assert exc_info.value.__cause__ is None


async def test_url_credentials_absolute_redirect(
    hass: HomeAssistant, server: TestServer
) -> None:
    """Test that URL credentials are kept on an absolute same-origin redirect."""
    url = (
        server.make_url("/redirect")
        .with_query(to=_url(server, "/basic"))
        .with_user(USERNAME)
        .with_password(PASSWORD)
    )

    result = await async_download_url(hass, str(url))

    assert result.content == BODY


async def test_error_not_chained(hass: HomeAssistant) -> None:
    """Test that the aiohttp error, which can hold the URL, isn't chained."""
    hass.config.allowlist_external_urls = {"http://127.0.0.1:1/"}

    with pytest.raises(DownloadConnectionError) as exc_info:
        await async_download_url(hass, "http://127.0.0.1:1/file?token=abc")

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__
