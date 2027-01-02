"""Download URLs given in actions, with limits and the URL allowlist."""

import asyncio
from collections.abc import AsyncIterator, Callable, Collection, Coroutine, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from functools import partial
import io
import logging
import mimetypes
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Literal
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
_CONNECT_TIMEOUT = 30.0
_READ_TIMEOUT = 30.0
_CHUNK_SIZE = 64 * 1024
_PATH_SEPARATORS = re.compile(r"[/\\]")
_MAX_PATH_DECODES = 5

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MEDIA_TYPES = ("image/", "video/", "audio/")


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
    on other origins, since any of them can hold a secret. A Host header isn't
    allowed, since it could select a virtual host the allowlist doesn't cover.
    """
    max_redirects: int = DEFAULT_MAX_REDIRECTS
    allowed_content_types: Collection[str] | None = None
    """Content types that are allowed.

    An entry that ends with "/" allows the whole type, for example "image/".
    Other entries must match exactly, for example "application/pdf".
    """
    add_file_extension: bool = True
    """Add the extension of an image, video or audio type to a file name without one.

    Turn it off to keep the file name as the server gives it, for example when
    users already expect the names of saved files.
    """
    allowlist_warn_only: bool = False
    """Download URLs that aren't in allowlist_external_urls, for a deprecation period.

    The URL and redirect targets that aren't allowlisted are still downloaded,
    and their origins are in DownloadInfo.not_allowed_origins. The caller must
    log a warning and create a repair issue that tells the user to add them to
    allowlist_external_urls before the deprecation period ends. URLs with an
    encoded dot segment in the path are still rejected.

    Redirects to hosts that aren't allowlisted are followed, also into the LAN,
    as before the integration used the helper. The session only blocks redirects
    to loopback and unspecified addresses, and only from an origin that isn't
    loopback or unspecified itself.
    The first URL isn't checked either: a caller that already rejects a first
    URL that isn't allowlisted must keep that check during the period.

    Temporary: this option is removed when the last deprecation period ends.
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
    With DownloadOptions.add_file_extension, a name without an extension gets
    the extension of an image, video or audio content type.
    """
    size: int
    """The number of bytes received."""
    not_allowed_origins: tuple[str, ...] = ()
    """Origins of the URL and redirect targets that aren't allowlisted.

    Each origin ends with "/", so it can be added to allowlist_external_urls as
    it is without allowing other hosts or ports. It allows the whole host, also
    when the user allowlisted only a path on that host.

    Only set with DownloadOptions.allowlist_warn_only. Temporary, removed with
    that option.
    """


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


class DownloadTargetNotAllowedError(DownloadError, ServiceValidationError):
    """The target is not in allowlist_external_dirs."""

    def __init__(self, url: URL | str, target: Path) -> None:
        """Initialize the error."""
        super().__init__("download_target_not_allowed", url, path=str(target))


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


class DownloadCertificateError(DownloadError):
    """The TLS certificate of the server could not be verified."""

    def __init__(self, url: URL | str) -> None:
        """Initialize the error."""
        super().__init__("download_certificate_error", url)


class DownloadContentTypeError(DownloadError):
    """The content type of the download is not allowed."""

    def __init__(self, url: URL | str, content_type: str | None) -> None:
        """Initialize the error."""
        super().__init__(
            "download_content_type_not_allowed",
            url,
            content_type=content_type or "none",
        )


def add_file_extension(name: str, content_type: str | None) -> str:
    """Return the name with the extension of an image, video or audio type.

    A name that already has an extension, and a name for another content type,
    is returned unchanged.
    """
    if (
        os.path.splitext(name)[1]
        or content_type is None
        or not content_type.lower().startswith(_MEDIA_TYPES)
    ):
        return name
    return name + (mimetypes.guess_extension(content_type, strict=False) or "")


async def async_download_url(
    hass: HomeAssistant, url: str, options: DownloadOptions | None = None
) -> DownloadResult:
    """Download a URL from an action, checking the allowlist on every hop."""
    content = bytearray()

    async def write(chunk: bytes) -> None:
        content.extend(chunk)

    info = await _async_download(hass, url, options or DownloadOptions(), write)
    return DownloadResult(
        url=info.url,
        content_type=info.content_type,
        filename=info.filename,
        size=info.size,
        not_allowed_origins=info.not_allowed_origins,
        content=bytes(content),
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
    replaces the target only when the download is complete. The target must be
    in allowlist_external_dirs. A link to an existing file is resolved first,
    and that file is checked and replaced. A link to a missing file is replaced
    itself.

    Errors are DownloadError subclasses, and the translated HomeAssistantError
    from homeassistant.helpers.os_error when the file can't be written.
    """
    options = options or DownloadOptions()
    if target is not None:
        target = await hass.async_add_executor_job(
            _resolve_allowed_target, hass, url, target
        )
    staging = await _async_create_staging_file(
        hass, None if target is None else target.parent
    )
    try:
        info = await _async_download_file(hass, url, options, staging, target)
    except BaseException:
        await _async_run_file_job(hass, _discard_staging_file, staging)
        raise
    path = staging.path if target is None else target
    try:
        yield DownloadedFile(
            url=info.url,
            content_type=info.content_type,
            filename=info.filename,
            size=info.size,
            not_allowed_origins=info.not_allowed_origins,
            path=path,
        )
    except BaseException:
        if target is None:
            await _async_run_file_job(hass, _remove_file_after_error, path)
        raise
    if target is None:
        try:
            await _async_run_file_job(hass, _remove_file, path)
        except OSError as err:
            raise os_write_error(err, str(path)) from err


@dataclass(slots=True, kw_only=True)
class _StagingFile:
    """A file that a download is written to."""

    path: Path
    file: io.FileIO


async def _async_create_staging_file(
    hass: HomeAssistant, directory: Path | None
) -> _StagingFile:
    """Create a staging file, also removed when the caller is cancelled."""
    future = hass.async_add_executor_job(_create_staging_file, directory)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        future.add_done_callback(partial(_async_discard_created_file, hass))
        raise


@callback
def _async_discard_created_file(
    hass: HomeAssistant, future: asyncio.Future[_StagingFile]
) -> None:
    """Discard a staging file that was created after its caller was cancelled."""
    if not future.cancelled() and future.exception() is None:
        hass.async_add_executor_job(_discard_staging_file, future.result())


async def _async_download_file(
    hass: HomeAssistant,
    url: str,
    options: DownloadOptions,
    staging: _StagingFile,
    target: Path | None,
) -> DownloadInfo:
    """Download a URL into the staging file, then move it to the target."""

    async def write(chunk: bytes) -> None:
        try:
            await _async_run_file_job(hass, _write_chunk, staging.file, chunk)
        except OSError as err:
            raise os_write_error(err, str(staging.path)) from err

    info = await _async_download(hass, url, options, write)
    try:
        await _async_run_file_job(hass, _finish_staging_file, staging, target)
    except OSError as err:
        raise os_write_error(err, str(target or staging.path)) from err
    return info


async def _async_run_file_job[*_Ts](
    hass: HomeAssistant, job: Callable[[*_Ts], None], *args: *_Ts
) -> None:
    """Run a job on the staging file and let it finish also when cancelled.

    Cleanup closes the file, which must not happen while a job still uses it.
    """
    future = hass.async_add_executor_job(job, *args)
    cancelled: asyncio.CancelledError | None = None
    # wait doesn't cancel the job, and it waits again after each cancellation
    while not future.done():
        try:
            await asyncio.wait((future,))
        except asyncio.CancelledError as err:
            cancelled = err
    if cancelled is None:
        future.result()
        return
    if not future.cancelled():
        # The cancellation wins over an error of the job
        future.exception()
    raise cancelled


async def _async_download(
    hass: HomeAssistant,
    url: str,
    options: DownloadOptions,
    write: Callable[[bytes], Coroutine[Any, Any, None]],
) -> DownloadInfo:
    """Download a URL and give the body to write in chunks."""
    _validate_options(options)
    # The URLs requested so far, so errors name the origin of the last one
    hops = [_parse_url(url)]
    not_allowed: list[URL] = []
    try:
        async with asyncio.timeout(options.timeout):
            response = await _async_request(hass, hops, not_allowed, options)
            async with response:
                info = await _async_read_response(response, options, write)
    # Not chained, as aiohttp errors can hold the whole URL
    except TimeoutError as err:
        _LOGGER.debug(
            "Download from %s timed out: %s", _url_origin(hops[-1]), type(err).__name__
        )
        raise DownloadTimeoutError(hops[-1]) from None
    except aiohttp.ClientConnectorCertificateError:
        raise DownloadCertificateError(hops[-1]) from None
    except aiohttp.ClientError as err:
        _LOGGER.debug(
            "Download from %s failed: %s", _url_origin(hops[-1]), type(err).__name__
        )
        raise DownloadConnectionError(hops[-1]) from None
    # The trailing slash keeps an allowlist entry from matching other hosts or ports
    info.not_allowed_origins = tuple(
        dict.fromkeys(f"{not_allowed_url.origin()}/" for not_allowed_url in not_allowed)
    )
    return info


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
    not_allowed: list[URL],
    options: DownloadOptions,
) -> aiohttp.ClientResponse:
    """Request the URL in hops and follow redirects, checking every hop.

    Every redirect target is added to hops. With allowlist_warn_only, a hop
    that isn't allowlisted is added to not_allowed instead of rejected.
    """
    url = hops[0]
    session = _async_get_session(hass, options.verify_ssl)
    # connect also covers the wait for a free connection in the pool
    timeout = aiohttp.ClientTimeout(
        total=None,
        connect=_CONNECT_TIMEOUT,
        sock_connect=_CONNECT_TIMEOUT,
        sock_read=_READ_TIMEOUT,
    )
    origin = url.origin()
    headers = CIMultiDict(options.headers or {})
    if hdrs.HOST in headers:
        raise DownloadRequestInvalidError(url)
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
        except ValueError:
            # The error can hold the credentials
            raise DownloadRequestInvalidError(url) from None
    # Request middlewares replace the session's, which hold the SSRF redirect check
    middlewares = None
    if auth is not None and auth.method == "digest" and auth.username is not None:
        try:
            digest_auth = aiohttp.DigestAuthMiddleware(auth.username, auth.password)
        except ValueError:
            # The error can hold the credentials
            raise DownloadRequestInvalidError(url) from None
        middlewares = (*session._middlewares, digest_auth)  # noqa: SLF001

    for _ in range(options.max_redirects + 1):
        if _has_dot_segment(url):
            raise UrlNotAllowedError(url)
        if not hass.config.is_allowed_external_url(str(url.with_user(None))):
            if not options.allowlist_warn_only:
                raise UrlNotAllowedError(url)
            not_allowed.append(url)
            _LOGGER.debug(
                "Downloading from %s, which is not in allowlist_external_urls",
                _url_origin(url),
            )
        else:
            _LOGGER.debug("Downloading from %s", _url_origin(url))
        request_kwargs: dict[str, Any] = {
            "allow_redirects": False,
            "timeout": timeout,
        }
        if _is_same_origin(url, origin):
            if auth is not None and url.user is not None:
                # aiohttp would send the URL credentials, not the configured auth
                raise DownloadRequestInvalidError(url)
            request_kwargs["headers"] = headers
            request_kwargs["middlewares"] = middlewares
        try:
            response = await session.get(url, **request_kwargs)
        except aiohttp.ClientSSLError:
            # Certificate errors are also ValueErrors
            raise
        except ValueError:
            # For example credentials in the URL and an Authorization header
            # from the caller.
            # The error can hold the URL with its credentials.
            raise DownloadRequestInvalidError(url) from None
        if response.status not in _REDIRECT_STATUSES:
            return response
        location = response.headers.get(hdrs.LOCATION)
        response.release()
        if not location:
            raise DownloadHttpError(url, response.status)
        try:
            url = url.join(URL(location))
        except ValueError:
            # Not chained, as the error can hold the URL with its credentials
            raise DownloadHttpError(url, response.status) from None
        if url.scheme not in _ALLOWED_SCHEMES or not url.host:
            raise DownloadHttpError(hops[-1], response.status)
        if (
            url.user is None
            and hops[0].user is not None
            and _is_same_origin(url, origin)
        ):
            # An absolute Location drops the credentials of the first URL
            url = url.with_user(hops[0].user).with_password(hops[0].password)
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
    filename = _response_file_name(response)
    if filename is not None and options.add_file_extension:
        filename = add_file_extension(filename, content_type)
    return DownloadInfo(
        url=str(url.with_user(None)),
        content_type=content_type,
        filename=filename,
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
    except ValueError:
        # Not chained, as the error can hold the URL with its credentials
        raise DownloadUrlInvalidError(url) from None
    if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.host:
        raise DownloadUrlInvalidError(parsed)
    return parsed


def _has_dot_segment(url: URL) -> bool:
    """Return if the decoded path has a "." or ".." segment.

    yarl removes these segments from the path, but not when the slashes around
    them are encoded. A server that decodes the slashes can then serve a path
    outside the allowlisted path prefix. The path is decoded again, for servers
    that decode more than once. A path that is still encoded after
    _MAX_PATH_DECODES rounds is treated as having a dot segment.
    """
    path = url.path
    for _ in range(_MAX_PATH_DECODES):
        if (decoded := unquote(path)) == path:
            # Some servers drop ";" parameters from a segment before they resolve it
            return any(
                segment.partition(";")[0] in (".", "..")
                for segment in _PATH_SEPARATORS.split(path)
            )
        path = decoded
    return True


def _is_same_origin(url: URL, origin: URL) -> bool:
    """Return whether credentials for origin may be sent to url."""
    return (url.scheme, url.host, url.port) == (origin.scheme, origin.host, origin.port)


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


def _resolve_allowed_target(hass: HomeAssistant, url: str, target: Path) -> Path:
    """Resolve the target and check it against allowlist_external_dirs.

    The target is resolved in the same way as hass.config.is_allowed_path, and
    the resolved path is the path that is written, so a link that changes after
    the check can't move the download.
    """
    try:
        if target.exists():
            resolved = target.resolve()
        else:
            resolved = target.parent.resolve() / target.name
    except OSError, RuntimeError:
        raise DownloadTargetNotAllowedError(url, target) from None
    for allowed_dir in hass.config.allowlist_external_dirs:
        # The staging file is created in the parent, so it must be allowed too
        if resolved.parent.is_relative_to(allowed_dir):
            return resolved
    raise DownloadTargetNotAllowedError(url, target)


def _create_staging_file(directory: Path | None) -> _StagingFile:
    """Create an empty file that only the owner can read.

    Without a directory, it is created in the temporary directory.
    """
    if directory is None:
        try:
            directory = Path(tempfile.gettempdir())
        except OSError as err:
            raise HomeAssistantError(
                translation_domain=HOMEASSISTANT_DOMAIN,
                translation_key="download_no_temp_dir",
            ) from err
    try:
        return _create_staging_file_in(directory)
    except OSError as err:
        raise os_write_error(err, str(directory)) from err


def _create_staging_file_in(directory: Path) -> _StagingFile:
    """Create an empty file that only the owner can read in directory."""
    path, fd = _create_new_file(directory, 0o600)
    return _StagingFile(path=path, file=io.FileIO(fd, "w"))


def _new_file_mode(directory: Path) -> int:
    """Return the permissions a new file in directory gets with the umask."""
    path, fd = _create_new_file(directory, 0o666)
    try:
        return os.fstat(fd).st_mode & 0o777
    finally:
        os.close(fd)
        _remove_file(path)


def _create_new_file(directory: Path, mode: int) -> tuple[Path, int]:
    """Create a new file with a random name and return it open for writing."""
    while True:
        path = directory / f".ha_download_{os.urandom(8).hex()}"
        try:
            # O_EXCL also fails on a symlink, so no other file is written to
            return path, os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        except FileExistsError:
            continue


def _write_chunk(file: io.FileIO, chunk: bytes) -> None:
    """Write a whole chunk to an unbuffered file."""
    view = memoryview(chunk)
    while view:
        view = view[file.write(view) or 0 :]


def _finish_staging_file(staging: _StagingFile, target: Path | None) -> None:
    """Close the staging file and move it to the target.

    The target keeps its permissions and group, a new target gets its
    permissions from the umask.
    """
    if target is not None:
        fd = staging.file.fileno()
        try:
            target_stat = target.stat()
        except FileNotFoundError:
            mode = _new_file_mode(target.parent)
        else:
            mode = _keep_target_group(fd, target_stat)
        os.fchmod(fd, mode)
    staging.file.close()
    if target is not None:
        staging.path.replace(target)


def _keep_target_group(fd: int, target_stat: os.stat_result) -> int:
    """Give the staging file the group of the target and return the mode to use.

    When the group can't be changed, the group permissions are removed, so the
    group of the staging file doesn't get access that the target didn't give it.
    """
    mode = target_stat.st_mode & 0o777
    if os.fstat(fd).st_gid == target_stat.st_gid:
        return mode
    try:
        os.fchown(fd, -1, target_stat.st_gid)
    except OSError:
        return mode & ~0o070
    return mode


def _discard_staging_file(staging: _StagingFile) -> None:
    """Close and remove a staging file."""
    with suppress(OSError):
        staging.file.close()
    _remove_file_after_error(staging.path)


def _remove_file(path: Path) -> None:
    """Remove a file if it exists."""
    path.unlink(missing_ok=True)


def _remove_file_after_error(path: Path) -> None:
    """Remove a file if it exists, as cleanup after an error.

    A failure is logged and not raised, so it doesn't hide the error that led
    to the cleanup.
    """
    try:
        _remove_file(path)
    except OSError as err:
        _LOGGER.warning(
            "Could not remove the temporary download file %s: %s", path, err
        )
