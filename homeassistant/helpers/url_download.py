"""Download URLs given in actions, with limits and the URL allowlist."""

import asyncio
from collections.abc import AsyncIterator, Callable, Collection, Coroutine, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import tempfile
from typing import Any, BinaryIO, Literal
from urllib.parse import unquote

import aiohttp
from aiohttp import hdrs
from multidict import CIMultiDict
from yarl import URL

from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util.hass_dict import HassKey

from .aiohttp_client import async_create_clientsession
from .os_error import os_write_error

_LOGGER = logging.getLogger(__name__)

DATA_SESSIONS: HassKey[dict[bool, aiohttp.ClientSession]] = HassKey(
    "url_download_sessions"
)

DEFAULT_MAX_SIZE = 20 * 1024 * 1024
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_REDIRECTS = 5

# Stay on when there is no total timeout, so a stalled server still fails
_CONNECT_TIMEOUT = 10.0
_READ_TIMEOUT = 30.0
_CHUNK_SIZE = 64 * 1024

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True, slots=True, kw_only=True)
class DownloadAuth:
    """Credentials for a download.

    The credentials are only sent to the origin of the first URL.
    """

    method: Literal["basic", "digest", "bearer"]
    username: str | None = None
    password: str = field(repr=False)
    """The password, or the token for bearer."""

    def __post_init__(self) -> None:
        """Check that basic and digest auth have a username."""
        if self.method != "bearer" and self.username is None:
            raise ValueError(f"{self.method} auth needs a username")


@dataclass(slots=True, kw_only=True)
class DownloadOptions:
    """Options for a download."""

    max_size: int = DEFAULT_MAX_SIZE
    """Largest allowed body in bytes. The limit can't be turned off."""
    timeout: float | None = DEFAULT_TIMEOUT
    """Total timeout in seconds. None: no total timeout.

    Connect and read timeouts stay on also without a total timeout, but a server
    that keeps sending slowly is then not limited in time.
    """
    verify_ssl: bool = True
    auth: DownloadAuth | None = None
    headers: Mapping[str, str] | None = field(default=None, repr=False)
    """Extra request headers.

    They are only sent to the origin of the first URL, not to redirect targets
    on other origins, since any of them can hold a secret.
    """
    max_redirects: int = DEFAULT_MAX_REDIRECTS
    allowed_content_types: Collection[str] | None = None
    """Content types that are allowed.

    An entry that ends with "/" allows the whole type, for example "image/".
    Other entries must match exactly, for example "application/pdf".
    """


@dataclass(slots=True, kw_only=True)
class DownloadInfo:
    """Information about a finished download."""

    url: str
    """The final URL, after redirects, without credentials."""
    content_type: str | None
    filename: str | None
    """A file name from Content-Disposition or the URL path.

    Path parts, non-printable characters and surrounding spaces are removed.
    The name can still start with a dot or be too long for a file system.
    """
    size: int
    """The number of bytes received."""


@dataclass(slots=True, kw_only=True)
class DownloadResult(DownloadInfo):
    """A download in memory."""

    content: bytes


@dataclass(slots=True, kw_only=True)
class DownloadedFile(DownloadInfo):
    """A download on disk."""

    path: Path
    """The target, or the temporary file that is removed on exit."""


class DownloadError(HomeAssistantError):
    """Base class for download errors."""

    def __init__(
        self, translation_key: str, url: URL | str, **placeholders: str
    ) -> None:
        """Initialize the error. Only the URL's origin goes in the message."""
        super().__init__(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key=translation_key,
            translation_placeholders={"origin": _url_origin(url), **placeholders},
        )


class UrlNotAllowedError(DownloadError, ServiceValidationError):
    """The URL or a redirect target is not in allowlist_external_urls."""

    def __init__(self, url: URL | str) -> None:
        """Initialize the error."""
        super().__init__("download_url_not_allowed", url)


class DownloadUrlInvalidError(DownloadError, ServiceValidationError):
    """The URL is not an absolute http or https URL."""

    def __init__(self, url: URL | str) -> None:
        """Initialize the error."""
        super().__init__("download_url_invalid", url)


class DownloadRequestInvalidError(DownloadError, ServiceValidationError):
    """The URL, the credentials or the headers can't be sent."""

    def __init__(self, url: URL | str) -> None:
        """Initialize the error."""
        super().__init__("download_request_invalid", url)


class DownloadTooLargeError(DownloadError):
    """The download is larger than the size limit."""

    def __init__(self, url: URL | str, max_size: int) -> None:
        """Initialize the error."""
        super().__init__("download_too_large", url, max_size=str(max_size))


class DownloadTimeoutError(DownloadError):
    """The download timed out."""

    def __init__(self, url: URL | str) -> None:
        """Initialize the error."""
        super().__init__("download_timeout", url)


class DownloadHttpError(DownloadError):
    """The server answered with an HTTP error status."""

    def __init__(self, url: URL | str, status: int) -> None:
        """Initialize the error."""
        super().__init__("download_http_error", url, status=str(status))
        self.status = status


class DownloadTooManyRedirectsError(DownloadError):
    """The download was redirected too many times."""

    def __init__(self, url: URL | str, max_redirects: int) -> None:
        """Initialize the error."""
        super().__init__(
            "download_too_many_redirects", url, max_redirects=str(max_redirects)
        )


class DownloadConnectionError(DownloadError):
    """The download failed because of a connection error."""

    def __init__(self, url: URL | str) -> None:
        """Initialize the error."""
        super().__init__("download_connection_error", url)


class DownloadContentTypeError(DownloadError):
    """The content type of the download is not allowed."""

    def __init__(self, url: URL | str, content_type: str | None) -> None:
        """Initialize the error."""
        super().__init__(
            "download_content_type_not_allowed",
            url,
            content_type=content_type or "none",
        )


async def async_download_url(
    hass: HomeAssistant, url: str, options: DownloadOptions | None = None
) -> DownloadResult:
    """Download a URL from an action, checking the allowlist on every hop."""
    return await _async_download_bytes(
        hass, url, options or DownloadOptions(), check_allowlist=True
    )


@asynccontextmanager
async def async_download_url_to_file(
    hass: HomeAssistant,
    url: str,
    options: DownloadOptions | None = None,
    *,
    target: Path | None = None,
) -> AsyncIterator[DownloadedFile]:
    """Download a URL from an action to a file, checking the allowlist on every hop.

    Without a target, the download goes to a temporary file that is removed on
    exit. With a target, the download goes to a temporary file next to it, which
    replaces the target only when the download is complete. The caller checks
    that the target is a path that may be written.

    Errors are DownloadError subclasses, and the translated HomeAssistantError
    from homeassistant.helpers.os_error when the file can't be written.
    """
    options = options or DownloadOptions()
    directory = None if target is None else target.parent
    path = await hass.async_add_executor_job(_create_temp_file, directory)
    try:
        info = await _async_download_file(hass, url, options, path)
        if target is not None:
            try:
                await hass.async_add_executor_job(path.replace, target)
            except OSError as err:
                raise os_write_error(err, str(target)) from err
            path = target
    except BaseException:
        await hass.async_add_executor_job(_remove_file, path)
        raise
    try:
        yield DownloadedFile(
            url=info.url,
            content_type=info.content_type,
            filename=info.filename,
            size=info.size,
            path=path,
        )
    finally:
        if target is None:
            await hass.async_add_executor_job(_remove_file, path)


async def _async_fetch_url(
    hass: HomeAssistant,
    url: str,
    options: DownloadOptions | None = None,
    *,
    follow_redirects: bool = True,
) -> DownloadResult:
    """Download a URL with limits and no URL policy.

    Private until it is opened for URLs from configuration, entities and devices.
    """
    return await _async_download_bytes(
        hass,
        url,
        options or DownloadOptions(),
        check_allowlist=False,
        follow_redirects=follow_redirects,
    )


async def _async_download_bytes(
    hass: HomeAssistant,
    url: str,
    options: DownloadOptions,
    *,
    check_allowlist: bool,
    follow_redirects: bool = True,
) -> DownloadResult:
    """Download a URL into memory."""
    content = bytearray()

    async def write(chunk: bytes) -> None:
        content.extend(chunk)

    info = await _async_download(
        hass,
        url,
        options,
        write,
        check_allowlist=check_allowlist,
        follow_redirects=follow_redirects,
    )
    return DownloadResult(
        url=info.url,
        content_type=info.content_type,
        filename=info.filename,
        size=info.size,
        content=bytes(content),
    )


async def _async_download_file(
    hass: HomeAssistant, url: str, options: DownloadOptions, path: Path
) -> DownloadInfo:
    """Download a URL into a file, writing in the executor."""
    try:
        file = await hass.async_add_executor_job(path.open, "wb")
    except OSError as err:
        raise os_write_error(err, str(path)) from err

    async def write(chunk: bytes) -> None:
        try:
            await hass.async_add_executor_job(_write_chunk, file, chunk)
        except OSError as err:
            raise os_write_error(err, str(path)) from err

    try:
        return await _async_download(hass, url, options, write, check_allowlist=True)
    finally:
        await hass.async_add_executor_job(file.close)


async def _async_download(
    hass: HomeAssistant,
    url: str,
    options: DownloadOptions,
    write: Callable[[bytes], Coroutine[Any, Any, None]],
    *,
    check_allowlist: bool,
    follow_redirects: bool = True,
) -> DownloadInfo:
    """Download a URL and give the body to write in chunks."""
    _validate_options(options)
    # The URLs requested so far, so errors name the origin of the last one
    hops = [_parse_url(url)]
    try:
        async with asyncio.timeout(options.timeout):
            response = await _async_request(
                hass,
                hops,
                options,
                check_allowlist=check_allowlist,
                follow_redirects=follow_redirects,
            )
            async with response:
                return await _async_read_response(response, options, write)
    except TimeoutError as err:
        raise DownloadTimeoutError(hops[-1]) from err
    except aiohttp.ClientError as err:
        raise DownloadConnectionError(hops[-1]) from err


def _validate_options(options: DownloadOptions) -> None:
    """Check the options that the type checker can't check."""
    if options.max_size <= 0:
        raise ValueError("max_size must be a positive number of bytes")
    if options.timeout is not None and options.timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds or None")
    if options.max_redirects < 0:
        raise ValueError("max_redirects can't be negative")
    if isinstance(options.allowed_content_types, str):
        raise TypeError("allowed_content_types must be a collection of strings")


async def _async_request(
    hass: HomeAssistant,
    hops: list[URL],
    options: DownloadOptions,
    *,
    check_allowlist: bool,
    follow_redirects: bool,
) -> aiohttp.ClientResponse:
    """Request the URL in hops and follow redirects, checking every hop.

    Every redirect target is added to hops.
    """
    url = hops[0]
    session = _async_get_session(hass, options.verify_ssl)
    timeout = aiohttp.ClientTimeout(
        total=None, sock_connect=_CONNECT_TIMEOUT, sock_read=_READ_TIMEOUT
    )
    origin = url.origin()
    headers = CIMultiDict(options.headers or {})
    auth = options.auth
    if auth is not None and hdrs.AUTHORIZATION in headers:
        # Like aiohttp does for digest auth with an Authorization header
        raise DownloadRequestInvalidError(url)
    if auth is not None and auth.method == "bearer":
        headers[hdrs.AUTHORIZATION] = f"Bearer {auth.password}"
    elif auth is not None and auth.method == "basic" and auth.username is not None:
        try:
            headers[hdrs.AUTHORIZATION] = aiohttp.encode_basic_auth(
                auth.username, auth.password
            )
        except ValueError as err:
            raise DownloadRequestInvalidError(url) from err
    # Request middlewares replace the session's, which hold the SSRF redirect check
    middlewares = (
        (
            *session._middlewares,  # noqa: SLF001
            aiohttp.DigestAuthMiddleware(auth.username, auth.password),
        )
        if auth is not None and auth.method == "digest" and auth.username is not None
        else None
    )

    for _ in range(options.max_redirects + 1):
        if check_allowlist and not hass.config.is_allowed_external_url(
            str(url.with_user(None))
        ):
            raise UrlNotAllowedError(url)
        _LOGGER.debug("Downloading from %s", _url_origin(url))
        request_kwargs: dict[str, Any] = {
            "allow_redirects": False,
            "timeout": timeout,
        }
        if _is_same_origin(url, origin):
            request_kwargs["headers"] = headers
            request_kwargs["middlewares"] = middlewares
        try:
            response = await session.get(url, **request_kwargs)
        except ValueError as err:
            # For example credentials in the URL and an Authorization header
            raise DownloadRequestInvalidError(url) from err
        if not follow_redirects or response.status not in _REDIRECT_STATUSES:
            return response
        location = response.headers.get(hdrs.LOCATION)
        response.release()
        if not location:
            raise DownloadHttpError(url, response.status)
        try:
            url = url.join(URL(location))
        except ValueError as err:
            raise DownloadHttpError(url, response.status) from err
        if url.scheme not in _ALLOWED_SCHEMES or not url.host:
            raise DownloadHttpError(hops[-1], response.status)
        hops.append(url)
    raise DownloadTooManyRedirectsError(url, options.max_redirects)


@callback
def _async_get_session(hass: HomeAssistant, verify_ssl: bool) -> aiohttp.ClientSession:
    """Return the session for downloads.

    It keeps no cookies, so downloads can't see or set the cookies of the shared
    session that integrations use.
    """
    sessions = hass.data.setdefault(DATA_SESSIONS, {})
    if (session := sessions.get(verify_ssl)) is not None:
        return session
    # Without auto cleanup, so it isn't closed when a config entry unloads
    session = async_create_clientsession(
        hass,
        verify_ssl,
        auto_cleanup=False,
        cookie_jar=aiohttp.DummyCookieJar(),
    )
    sessions[verify_ssl] = session

    @callback
    def _async_close_session(_: Event) -> None:
        session.detach()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, _async_close_session)
    return session


async def _async_read_response(
    response: aiohttp.ClientResponse,
    options: DownloadOptions,
    write: Callable[[bytes], Coroutine[Any, Any, None]],
) -> DownloadInfo:
    """Check the response and read its body in chunks."""
    url = response.url
    if not 200 <= response.status < 300:
        raise DownloadHttpError(url, response.status)
    content_type = (
        response.content_type if hdrs.CONTENT_TYPE in response.headers else None
    )
    if options.allowed_content_types is not None and not _is_allowed_content_type(
        content_type, options.allowed_content_types
    ):
        raise DownloadContentTypeError(url, content_type)
    max_size = options.max_size
    if response.content_length is not None and response.content_length > max_size:
        raise DownloadTooLargeError(url, max_size)
    size = 0
    async for chunk in response.content.iter_chunked(_CHUNK_SIZE):
        size += len(chunk)
        if size > max_size:
            raise DownloadTooLargeError(url, max_size)
        await write(chunk)
    return DownloadInfo(
        url=str(url.with_user(None)),
        content_type=content_type,
        filename=_response_file_name(response),
        size=size,
    )


def _is_allowed_content_type(
    content_type: str | None, allowed_content_types: Collection[str]
) -> bool:
    """Return whether the content type matches an entry."""
    if content_type is None:
        return False
    # aiohttp gives the content type in lowercase
    return any(
        content_type.startswith(allowed.lower())
        if allowed.endswith("/")
        else content_type == allowed.lower()
        for allowed in allowed_content_types
    )


def _parse_url(url: str) -> URL:
    """Parse an absolute http or https URL."""
    try:
        parsed = URL(url)
    except ValueError as err:
        raise DownloadUrlInvalidError(url) from err
    if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.host:
        raise DownloadUrlInvalidError(parsed)
    return parsed


def _is_same_origin(url: URL, origin: URL) -> bool:
    """Return whether credentials for origin may be sent to url.

    An upgrade from http to https on the same host and default ports counts as
    the same origin.
    """
    if (url.scheme, url.host, url.port) == (origin.scheme, origin.host, origin.port):
        return True
    return (
        origin.scheme == "http"
        and url.scheme == "https"
        and url.host == origin.host
        and origin.is_default_port()
        and url.is_default_port()
    )


def _url_origin(url: URL | str) -> str:
    """Return scheme, host and port of a URL, without credentials, path or query."""
    try:
        return str(URL(url).origin())
    except ValueError:
        # Not an absolute URL, which may still contain secrets
        return "URL"


def _response_file_name(response: aiohttp.ClientResponse) -> str | None:
    """Return a file name from Content-Disposition or the URL path."""
    if (
        disposition := response.content_disposition
    ) is not None and disposition.filename:
        if name := _sanitize_file_name(disposition.filename):
            return name
    return _url_file_name(response.url)


def _url_file_name(url: URL) -> str | None:
    """Return the last path segment of a URL as a file name."""
    # Invalid UTF-8 becomes lone surrogates, which are dropped as non-printable
    return _sanitize_file_name(unquote(url.raw_name, errors="surrogateescape"))


def _sanitize_file_name(name: str) -> str | None:
    """Return the last path part without non-printable characters, or None."""
    # Also Windows separators, the file may be saved on any system
    name = name.replace("\\", "/").rpartition("/")[2]
    name = "".join(char for char in name if char.isprintable()).strip()
    if name in ("", ".", ".."):
        return None
    return name


def _create_temp_file(directory: Path | None) -> Path:
    """Create an empty temporary file.

    In a directory, the file is created with the umask like any other file,
    as it replaces the target.
    """
    try:
        return _create_temp_file_in(directory)
    except OSError as err:
        raise os_write_error(err, str(directory or tempfile.gettempdir())) from err


def _create_temp_file_in(directory: Path | None) -> Path:
    """Create an empty temporary file in directory or the temp directory."""
    if directory is None:
        with tempfile.NamedTemporaryFile(prefix="ha_download_", delete=False) as file:
            return Path(file.name)
    while True:
        path = directory / f".ha_download_{os.urandom(8).hex()}"
        try:
            path.open("xb").close()
        except FileExistsError:
            continue
        return path


def _write_chunk(file: BinaryIO, chunk: bytes) -> None:
    """Write a chunk and flush it, so a write error can't wait until close."""
    file.write(chunk)
    file.flush()


def _remove_file(path: Path) -> None:
    """Remove a file if it exists."""
    with suppress(FileNotFoundError):
        path.unlink()
