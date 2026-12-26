"""HTTP server implementation for the Home Assistant HTTP integration."""

import asyncio
from collections.abc import Collection
from dataclasses import dataclass
import datetime as dt
from functools import partial
from ipaddress import IPv4Network, IPv6Network, ip_network
import logging
import os
from pathlib import Path
import socket
import ssl
from tempfile import NamedTemporaryFile
from typing import Any, Final, cast, override

from aiohttp import web
from aiohttp.abc import AbstractStreamWriter
from aiohttp.http_parser import RawRequestMessage
from aiohttp.streams import StreamReader
from aiohttp.typedefs import JSONDecoder, StrOrURL
from aiohttp.web_exceptions import HTTPMovedPermanently, HTTPRedirection
from aiohttp.web_protocol import RequestHandler
from aiohttp.web_urldispatcher import AbstractResource
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from yarl import URL

from homeassistant.const import SERVER_PORT
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.http import (
    KEY_ALLOW_CONFIGURED_CORS,
    KEY_HASS,
    HomeAssistantView,
    current_request,
)
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.setup import async_when_setup
from homeassistant.util import dt as dt_util, ssl as ssl_util
from homeassistant.util.json import json_loads
from homeassistant.util.ssl import SSLProfile

from .auth import async_setup_auth
from .ban import setup_bans
from .config import _DEFAULT_CONFIG, ConfData, _strip_meta
from .const import (
    CONF_SERVER_HOST,
    CONF_SERVER_PORT,
    CONF_SSL_CERTIFICATE,
    CONF_SSL_KEY,
    CONF_SSL_PEER_CERTIFICATE,
    CONF_SSL_PEER_CERTIFICATE_REMOTE,
    CONF_SSL_PROFILE,
    CONF_TRUSTED_PROXIES,
    ENV_SUPERVISOR,
    is_supervisor_unix_socket_request,
)
from .cors import setup_cors
from .forwarded import async_setup_forwarded
from .headers import setup_headers
from .request_context import setup_request_context
from .security_filter import setup_security_filter
from .static import CACHE_HEADERS, CachingStaticResource
from .web_runner import HomeAssistantUnixSite

_LOGGER: Final = logging.getLogger(__name__)

MAX_CLIENT_SIZE: Final = 1024**2 * 16
MAX_LINE_SIZE: Final = 24570

# How often the certificate files are checked for a renewal
SSL_RELOAD_INTERVAL: Final = dt.timedelta(hours=1)

# The device, inode, size, change and modification time of each SSL file
type _SSLFilesState = tuple[tuple[int, int, int, int, int], ...]

_HAS_IPV6 = hasattr(socket, "AF_INET6")
DEFAULT_BIND = ["0.0.0.0", "::"] if _HAS_IPV6 else ["0.0.0.0"]
_WILDCARD_ADDRESSES: Final = frozenset({"0.0.0.0", "::"})


@dataclass(slots=True)
class StaticPathConfig:
    """Configuration for a static path."""

    url_path: str
    path: str
    cache_headers: bool = True


_STATIC_CLASSES = {
    True: CachingStaticResource,
    False: web.StaticResource,
}


def _comparable_config(conf: ConfData) -> ConfData:
    """Return the config without metadata, and without the SSL profile if unused.

    Without a certificate the profile has no effect, so a default config
    persisted with an earlier default profile is still the default config.
    """
    conf = _strip_meta(conf)
    if CONF_SSL_CERTIFICATE not in conf:
        conf.pop(CONF_SSL_PROFILE, None)
    return conf


def make_server(
    hass: HomeAssistant,
    conf: ConfData,
    supervisor_unix_socket_path: Path | None = None,
) -> HomeAssistantHTTP:
    """Create a server instance for the given config."""
    return HomeAssistantHTTP(
        hass,
        server_host=conf.get(CONF_SERVER_HOST, DEFAULT_BIND),
        server_port=conf[CONF_SERVER_PORT],
        ssl_certificate=conf.get(CONF_SSL_CERTIFICATE),
        ssl_peer_certificate=conf.get(CONF_SSL_PEER_CERTIFICATE),
        ssl_peer_certificate_remote=conf[CONF_SSL_PEER_CERTIFICATE_REMOTE],
        ssl_key=conf.get(CONF_SSL_KEY),
        # The loaded config stores trusted proxies as strings
        # (JSON-serializable); the forwarded middleware needs
        # IPv4Network/IPv6Network objects.
        trusted_proxies=[
            ip_network(proxy) for proxy in conf.get(CONF_TRUSTED_PROXIES) or []
        ],
        ssl_profile=conf[CONF_SSL_PROFILE],
        supervisor_unix_socket_path=supervisor_unix_socket_path,
        # Only the unconfigured default config on the new Supervisor default
        # port bridges the previous one.
        port_transition=(
            ENV_SUPERVISOR in os.environ
            and _comparable_config(conf) == _comparable_config(_DEFAULT_CONFIG)
            and conf[CONF_SERVER_PORT] != SERVER_PORT
        ),
    )


def _resolve_hosts(hosts: list[str]) -> list[tuple[str, int, tuple[Any, ...]]]:
    """Resolve hosts to (host, family, sockaddr) like create_server() does."""
    resolved: list[tuple[str, int, tuple[Any, ...]]] = []
    for host in hosts:
        try:
            infos = socket.getaddrinfo(
                host,
                None,
                type=socket.SOCK_STREAM,
                proto=socket.IPPROTO_TCP,
                flags=socket.AI_PASSIVE,
            )
        except (OSError, UnicodeError) as err:
            raise HomeAssistantError(
                f"Cannot resolve listen address {host!r}: {err}"
            ) from err
        resolved.extend((host, family, sockaddr) for family, _, _, _, sockaddr in infos)
    return resolved


async def async_verify_hosts_distinct(hass: HomeAssistant, hosts: list[str]) -> None:
    """Verify the configured hosts can all listen on the same port.

    Sockets of one address family conflict on a port when one of them is
    bound to the wildcard address. The server binds with
    ``SO_REUSEADDR``, which lets such sockets bind alongside each other while
    only one of them can listen, so the conflict would surface only once the
    server starts serving. Checking the resolved addresses catches it up
    front and without touching the configured port.

    Raises ``HomeAssistantError`` naming the conflicting hosts, or if a host
    cannot be resolved.
    """
    resolved = await hass.async_add_executor_job(_resolve_hosts, hosts)
    # Keyed by the full sockaddr: the same IPv6 link-local address on two
    # interfaces (differing scope ID) binds two distinct endpoints.
    seen: dict[int, dict[tuple[Any, ...], str]] = {}
    for host, family, sockaddr in resolved:
        family_seen = seen.setdefault(family, {})
        if sockaddr in family_seen:
            # create_server() binds each resolved endpoint only once.
            continue
        if family_seen and (
            sockaddr[0] in _WILDCARD_ADDRESSES
            or any(seen_addr[0] in _WILDCARD_ADDRESSES for seen_addr in family_seen)
        ):
            conflicting = next(iter(family_seen.values()))
            raise HomeAssistantError(
                f"Listen addresses {conflicting!r} and {host!r} overlap:"
                " both cannot listen on the same port"
            )
        family_seen[sockaddr] = host


async def async_verify_can_bind(hass: HomeAssistant, conf: ConfData) -> None:
    """Verify a server for ``conf`` can be created and its address bound.

    Used to validate a new user-supplied config before it is stored and
    applied via a restart; the sockets are released right away. Best effort:
    the address can still be taken by another process before the restart, so
    the setup fallback chain remains the safety net.

    Raises ``HomeAssistantError`` if the SSL configuration is unusable or the
    configured address cannot be bound.
    """
    await async_verify_hosts_distinct(hass, conf.get(CONF_SERVER_HOST, DEFAULT_BIND))
    server = make_server(hass, conf)
    try:
        await server.async_bind()
    except OSError as err:
        raise HomeAssistantError(
            f"Failed to create HTTP server at port {conf[CONF_SERVER_PORT]}: {err}"
        ) from err
    finally:
        await server.stop()


def _load_peer_certificate(ssl_peer_certificate: str) -> None:
    """Load the peer certificate authority into a throwaway SSL context."""
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_verify_locations(ssl_peer_certificate)


async def async_verify_peer_certificate(
    hass: HomeAssistant, ssl_peer_certificate: str
) -> None:
    """Verify the peer certificate authority file can be loaded.

    The local server only loads it when it serves SSL itself, while remote
    access loads it on its own, so it is checked separately here.

    Raises ``HomeAssistantError`` if the file cannot be loaded.
    """
    try:
        await hass.async_add_executor_job(_load_peer_certificate, ssl_peer_certificate)
    except (OSError, ssl.SSLError) as err:
        raise HomeAssistantError(
            f"Could not use SSL peer certificate from {ssl_peer_certificate}: {err}"
        ) from err


class HomeAssistantRequest(web.Request):
    """Home Assistant request object."""

    @override
    async def json(self, *, loads: JSONDecoder = json_loads) -> Any:
        """Return body as JSON."""
        # json_loads is a wrapper around orjson.loads that handles
        # bytes and str. We can pass the bytes directly to json_loads.
        return json_loads(await self.read())


class HomeAssistantApplication(web.Application):
    """Home Assistant application."""

    @override
    def _make_request(
        self,
        message: RawRequestMessage,
        payload: StreamReader,
        protocol: RequestHandler,
        writer: AbstractStreamWriter,
        task: asyncio.Task[None],
        _cls: type[web.Request] = HomeAssistantRequest,
    ) -> web.Request:
        """Create request instance."""
        return _cls(
            message,
            payload,
            protocol,
            writer,
            task,
            # loop will never be None when called from aiohttp
            loop=self._loop,  # type: ignore[arg-type]
            client_max_size=self._client_max_size,
        )


async def _serve_file_with_cache_headers(
    path: str, request: web.Request
) -> web.FileResponse:
    return web.FileResponse(path, headers=CACHE_HEADERS)


async def _serve_file(path: str, request: web.Request) -> web.FileResponse:
    return web.FileResponse(path)


class HomeAssistantHTTP:
    """HTTP server for Home Assistant."""

    def __init__(
        self,
        hass: HomeAssistant,
        ssl_certificate: str | None,
        ssl_peer_certificate: str | None,
        ssl_key: str | None,
        server_host: list[str] | None,
        server_port: int,
        trusted_proxies: list[IPv4Network | IPv6Network],
        ssl_profile: SSLProfile,
        supervisor_unix_socket_path: Path | None = None,
        port_transition: bool = False,
        ssl_peer_certificate_remote: bool = False,
    ) -> None:
        """Initialize the HTTP Home Assistant server."""
        self.app = HomeAssistantApplication(
            middlewares=[],
            client_max_size=MAX_CLIENT_SIZE,
            handler_args={
                "max_line_size": MAX_LINE_SIZE,
                "max_field_size": MAX_LINE_SIZE,
            },
        )
        self.hass = hass
        self.ssl_certificate = ssl_certificate
        self.ssl_peer_certificate = ssl_peer_certificate
        self.ssl_peer_certificate_remote = ssl_peer_certificate_remote
        self.ssl_key = ssl_key
        self.server_host = server_host
        self.server_port = server_port
        self.trusted_proxies = trusted_proxies
        self.ssl_profile = ssl_profile
        self.supervisor_unix_socket_path = supervisor_unix_socket_path
        self.runner: web.AppRunner | None = None
        self.supervisor_site: HomeAssistantUnixSite | None = None
        self.context: ssl.SSLContext | None = None
        # A certificate renewed on disk is loaded into a new context, which
        # new connections are switched to as they come in.
        self._reloaded_context: ssl.SSLContext | None = None
        self._ssl_files_loaded: _SSLFilesState | None = None
        self._ssl_files_seen: _SSLFilesState | None = None
        self._ssl_reload_unsub: CALLBACK_TYPE | None = None
        self._server: asyncio.Server | None = None
        # Redirect the previous default port to the active one, bound to
        # onboarding: it starts only while onboarding is pending and is torn
        # down when onboarding completes.
        self._port_transition = port_transition
        self._legacy_redirect_runner: web.AppRunner | None = None
        self._legacy_redirect_server: asyncio.Server | None = None
        self._requires_auth_resources: set[AbstractResource] = set()

    @property
    def remote_ssl_peer_certificate(self) -> str | None:
        """Return the peer certificate remote access must require, if any."""
        if not self.ssl_peer_certificate_remote:
            return None
        return self.ssl_peer_certificate

    async def async_bind(self) -> None:
        """Create the SSL context and the server, binding its sockets.

        Called during setup so that an unusable configuration surfaces before
        it is applied; serving starts later in ``start()``. Raises
        ``HomeAssistantError`` if the SSL configuration is unusable and
        ``OSError`` if the configured address cannot be bound.
        """
        if self.ssl_certificate:
            self.context = await self.hass.async_add_executor_job(
                self._load_ssl_context
            )
        self._server = await self._async_create_server()

    async def _async_create_server(self) -> asyncio.Server:
        """Create the (not yet serving) HTTP server, binding its sockets."""
        try:
            return await self.hass.loop.create_server(
                self._make_protocol,
                self.server_host if self.server_host is not None else DEFAULT_BIND,
                self.server_port,
                ssl=self.context,
                backlog=128,
                start_serving=False,
            )
        except UnicodeError as err:
            # create_server() raises UnicodeError for hosts the IDNA codec
            # cannot encode (e.g. a label longer than 63 characters);
            # normalize to OSError so callers only need to handle one error
            # type.
            raise OSError(f"error while resolving host: {err}") from err

    def _make_protocol(self) -> RequestHandler:
        """Create a protocol instance for an accepted connection.

        Connections are only accepted once ``start()`` has run, so the
        runner is set up by the time this is called.
        """
        runner = self.runner
        assert runner is not None and runner.server is not None
        return runner.server()

    async def async_initialize(
        self,
        *,
        cors_origins: list[str],
        use_x_forwarded_for: bool,
        login_threshold: int,
        is_ban_enabled: bool,
        use_x_frame_options: bool,
    ) -> None:
        """Initialize the server."""
        self.app[KEY_HASS] = self.hass
        self.app["hass"] = self.hass  # For backwards compatibility

        # Order matters, security filters middleware needs to go first,
        # forwarded middleware needs to go second.
        setup_security_filter(self.app)

        async_setup_forwarded(self.app, use_x_forwarded_for, self.trusted_proxies)

        setup_request_context(self.app, current_request)

        if is_ban_enabled:
            setup_bans(self.hass, self.app, login_threshold)

        await async_setup_auth(self.hass, self.app)

        setup_headers(self.app, use_x_frame_options)
        setup_cors(self.app, cors_origins)

    def register_view(self, view: HomeAssistantView | type[HomeAssistantView]) -> None:
        """Register a view with the WSGI server.

        The view argument must be a class that inherits from HomeAssistantView.
        It is optional to instantiate it before registering; this method will
        handle it either way.
        """
        if isinstance(view, type):
            # Instantiate the view, if needed
            view = view()

        if not hasattr(view, "url"):
            class_name = view.__class__.__name__
            raise AttributeError(f'{class_name} missing required attribute "url"')

        if not hasattr(view, "name"):
            class_name = view.__class__.__name__
            raise AttributeError(f'{class_name} missing required attribute "name"')

        routes = view.register(self.hass, self.app, self.app.router)
        if view.requires_auth and routes:
            self._requires_auth_resources.update(
                route.resource for route in routes if route.resource is not None
            )

    async def async_path_requires_auth(
        self, request: web.Request, raw_path: str
    ) -> bool:
        """Return whether raw_path resolves to a registered view requiring auth."""
        probe_request = request.clone(rel_url=URL.build(path=raw_path, encoded=True))
        for resource in self._requires_auth_resources:
            _, allowed_methods = await resource.resolve(probe_request)
            if allowed_methods:
                return True
        return False

    def register_redirect(
        self,
        url: str,
        redirect_to: StrOrURL,
        *,
        redirect_exc: type[HTTPRedirection] = HTTPMovedPermanently,
    ) -> None:
        """Register a redirect with the server.

        If given this must be either a string or callable. In case of a
        callable it's called with the url adapter that triggered the match and
        the values of the URL as keyword arguments and has to return the target
        for the redirect, otherwise it has to be a string with placeholders in
        rule syntax.
        """

        async def redirect(request: web.Request) -> web.StreamResponse:
            """Redirect to location."""
            # Should be instance of aiohttp.web_exceptions._HTTPMove.
            raise redirect_exc(redirect_to)  # type: ignore[arg-type,call-arg]

        self.app[KEY_ALLOW_CONFIGURED_CORS](
            self.app.router.add_route("GET", url, redirect)
        )

    def _make_static_resources(
        self, configs: Collection[StaticPathConfig]
    ) -> dict[str, CachingStaticResource | web.StaticResource | None]:
        """Create a list of static resources."""
        return {
            config.url_path: _STATIC_CLASSES[config.cache_headers](
                config.url_path, config.path
            )
            if os.path.isdir(config.path)
            else None
            for config in configs
        }

    async def async_register_static_paths(
        self, configs: Collection[StaticPathConfig]
    ) -> None:
        """Register a folder or file to serve as a static path."""
        resources = await self.hass.async_add_executor_job(
            self._make_static_resources, configs
        )
        self._async_register_static_paths(configs, resources)

    @callback
    def _async_register_static_paths(
        self,
        configs: Collection[StaticPathConfig],
        resources: dict[str, CachingStaticResource | web.StaticResource | None],
    ) -> None:
        """Register a folders or files to serve as a static path."""
        app = self.app
        allow_cors = app[KEY_ALLOW_CONFIGURED_CORS]
        for config in configs:
            if resource := resources[config.url_path]:
                app.router.register_resource(resource)
                allow_cors(resource)

            target = (
                _serve_file_with_cache_headers if config.cache_headers else _serve_file
            )
            allow_cors(
                self.app.router.add_route(
                    "GET", config.url_path, partial(target, config.path)
                )
            )

    def _create_ssl_context(self) -> ssl.SSLContext | None:
        context: ssl.SSLContext | None = None
        assert self.ssl_certificate is not None
        try:
            context = ssl_util.server_context(self.ssl_profile)
            context.load_cert_chain(self.ssl_certificate, self.ssl_key)
        except OSError as error:
            if not self.hass.config.recovery_mode:
                raise HomeAssistantError(
                    f"Could not use SSL certificate from {self.ssl_certificate}:"
                    f" {error}"
                ) from error
            _LOGGER.error(
                "Could not read SSL certificate from %s: %s",
                self.ssl_certificate,
                error,
            )
            try:
                context = self._create_emergency_ssl_context()
            except OSError as error2:
                _LOGGER.error(
                    "Could not create an emergency self signed ssl certificate: %s",
                    error2,
                )
                context = None
            else:
                # Fall through: a configured peer certificate must still be
                # enforced on the emergency context.
                _LOGGER.critical(
                    "Home Assistant is running in recovery mode with an emergency self"
                    " signed ssl certificate because the configured SSL certificate was"
                    " not usable"
                )

        if self.ssl_peer_certificate:
            if context is None:
                raise HomeAssistantError(
                    "Failed to create ssl context, no fallback available because a peer"
                    " certificate is required."
                )

            context.verify_mode = ssl.CERT_REQUIRED
            try:
                context.load_verify_locations(self.ssl_peer_certificate)
            except OSError as error:
                # Raise HomeAssistantError so the caller can tell an unusable
                # SSL configuration apart from a socket bind failure (OSError).
                raise HomeAssistantError(
                    f"Could not use SSL peer certificate from"
                    f" {self.ssl_peer_certificate}: {error}"
                ) from error

        return context

    def _ssl_files_state(self) -> _SSLFilesState:
        """Return what tells one version of the SSL files from another."""
        # The change time moves on every write, and when the modification
        # time is put back, so a renewal that keeps both size and modification
        # time is still seen.
        paths = (self.ssl_certificate, self.ssl_key, self.ssl_peer_certificate)
        stats = [os.stat(path) for path in paths if path]
        return tuple(
            (stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns, stat.st_mtime_ns)
            for stat in stats
        )

    def _load_ssl_context(self) -> ssl.SSLContext | None:
        """Create the SSL context and note which files it was made from."""
        try:
            self._ssl_files_loaded = self._ssl_files_state()
        except OSError:
            # Creating the context reports the file that cannot be read
            self._ssl_files_loaded = None
        return self._create_ssl_context()

    def _reload_ssl_context(self) -> ssl.SSLContext | None:
        """Return a context with the certificate on disk, if it changed."""
        state = self._ssl_files_state()
        if state == self._ssl_files_loaded:
            self._ssl_files_seen = None
            return None
        if state != self._ssl_files_seen:
            # Load the files once they are the same at two checks in a row,
            # so a renewal that is still being written is not loaded half way.
            self._ssl_files_seen = state
            return None
        assert self.ssl_certificate is not None
        context = self._create_ssl_context()
        # The first certificate in the file is the one that is served
        certificate = x509.load_pem_x509_certificate(
            Path(self.ssl_certificate).read_bytes()
        )
        if (state_after := self._ssl_files_state()) != state:
            # A renewal started while the files were being read, so what was
            # read may be half of it. Load them once they are the same at the
            # next check.
            self._ssl_files_seen = state_after
            return None
        # Raised before the files count as loaded, so a certificate that is
        # not valid yet is tried again at the next check without another
        # change to them.
        now = dt_util.utcnow()
        if now < certificate.not_valid_before_utc:
            raise HomeAssistantError(
                f"SSL certificate from {self.ssl_certificate} is not valid until"
                f" {certificate.not_valid_before_utc}"
            )
        if now > certificate.not_valid_after_utc:
            raise HomeAssistantError(
                f"SSL certificate from {self.ssl_certificate} expired on"
                f" {certificate.not_valid_after_utc}"
            )
        self._ssl_files_loaded = state
        return context

    async def _async_reload_ssl_context(self, _now: dt.datetime) -> None:
        """Pick up a renewed certificate without a restart."""
        try:
            context = await self.hass.async_add_executor_job(self._reload_ssl_context)
        except (OSError, ValueError, HomeAssistantError) as err:
            # Keep serving the certificate we have and try again at the next
            # check.
            _LOGGER.warning("Could not reload SSL certificate: %s", err)
            return
        if context is not None:
            self._reloaded_context = context
            _LOGGER.info("Reloaded SSL certificate from %s", self.ssl_certificate)

    def _select_ssl_context(
        self,
        ssl_object: ssl.SSLObject | ssl.SSLSocket,
        _server_name: str | None,
        _context: ssl.SSLContext,
    ) -> None:
        """Give a new connection the certificate that was loaded last."""
        if self._reloaded_context is not None:
            ssl_object.context = self._reloaded_context

    def _create_emergency_ssl_context(self) -> ssl.SSLContext:
        """Create an emergency ssl certificate so we can still startup."""
        context = ssl_util.server_context(self.ssl_profile)
        host: str
        try:
            host = cast(str, URL(get_url(self.hass, prefer_external=True)).host)
        except NoURLAvailableError:
            host = "homeassistant.local"
        key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(
                    NameOID.ORGANIZATION_NAME, "Home Assistant Emergency Certificate"
                ),
                x509.NameAttribute(NameOID.COMMON_NAME, host),
            ]
        )
        now = dt_util.utcnow()
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=30))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]),
                critical=False,
            )
            .sign(key, hashes.SHA256())
        )
        with NamedTemporaryFile() as cert_pem, NamedTemporaryFile() as key_pem:
            cert_pem.write(cert.public_bytes(serialization.Encoding.PEM))
            key_pem.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )
            cert_pem.flush()
            key_pem.flush()
            context.load_cert_chain(cert_pem.name, key_pem.name)
        return context

    async def async_start_supervisor_unix_socket(self) -> None:
        """Start listening on the Unix socket.

        This is called separately from start() to delay serving the Unix
        socket until the Supervisor user exists (created by the hassio
        integration).  Without this delay, Supervisor could connect before
        its user is available and receive 401 responses it won't retry.
        """
        if self.supervisor_unix_socket_path is None or self.runner is None:
            return
        self.supervisor_site = HomeAssistantUnixSite(
            self.runner, self.supervisor_unix_socket_path
        )
        try:
            await self.supervisor_site.start()
        except OSError as error:
            _LOGGER.error(
                "Failed to create HTTP server on unix socket %s: %s",
                self.supervisor_unix_socket_path,
                error,
            )
            self.supervisor_site = None
        else:
            _LOGGER.info(
                "Now listening on unix socket %s", self.supervisor_unix_socket_path
            )

    async def start(self) -> None:
        """Start the aiohttp server."""
        # Aiohttp freezes apps after start so that no changes can be made.
        # However in Home Assistant components can be discovered after boot.
        # This will now raise a RunTimeError.
        # To work around this we now prevent the router from getting frozen
        self.app._router.freeze = lambda: None  # type: ignore[method-assign]  # noqa: SLF001

        self.runner = web.AppRunner(
            self.app, handler_cancellation=True, shutdown_timeout=10
        )
        await self.runner.setup()

        # Setup either binds the server or fails, so it is always available
        # here.
        assert self._server is not None
        # Not in recovery mode, where a certificate that fails to load is
        # replaced by a self signed one.
        if self.context is not None and not self.hass.config.recovery_mode:
            self.context.sni_callback = self._select_ssl_context
            self._ssl_reload_unsub = async_track_time_interval(
                self.hass, self._async_reload_ssl_context, SSL_RELOAD_INTERVAL
            )
        await self._server.start_serving()

        _LOGGER.info("Now listening on port %d", self.server_port)

        if self._port_transition:
            # Defer to onboarding setup so async_is_onboarded and
            # async_add_listener see loaded onboarding data. onboarding is a
            # dependency of frontend, so it is always set up here.
            async_when_setup(
                self.hass, "onboarding", self._async_manage_port_transition
            )

    async def _async_manage_port_transition(
        self, hass: HomeAssistant, _component: str
    ) -> None:
        """Start the legacy-port redirect until onboarding completes."""
        from homeassistant.components import onboarding  # noqa: PLC0415

        if onboarding.async_is_onboarded(hass):
            return
        await self._async_start_legacy_redirect()
        if self._legacy_redirect_server is not None:
            onboarding.async_add_listener(hass, self._on_onboarding_complete)

    @callback
    def _on_onboarding_complete(self) -> None:
        """Tear down the transition once onboarding completes."""
        self.hass.async_create_task(self._async_stop_legacy_redirect())

    async def _async_start_legacy_redirect(self) -> None:
        """Redirect the previous default port to the active port."""
        target_port = self.server_port

        async def _redirect(request: web.Request) -> web.StreamResponse:
            # Temporary, method-preserving redirect so non-GET requests from
            # existing clients keep working during the transition.
            raise web.HTTPTemporaryRedirect(request.url.with_port(target_port))

        redirect_app = web.Application()
        redirect_app.router.add_route("*", "/{path:.*}", _redirect)
        self._legacy_redirect_runner = web.AppRunner(redirect_app)
        await self._legacy_redirect_runner.setup()
        try:
            self._legacy_redirect_server = await self._async_create_redirect_server()
        except OSError as error:
            _LOGGER.error(
                "Failed to start legacy port %d redirect: %s", SERVER_PORT, error
            )
            await self._legacy_redirect_runner.cleanup()
            self._legacy_redirect_runner = None
            return

        _LOGGER.info("Redirecting legacy port %d to port %d", SERVER_PORT, target_port)

    async def _async_create_redirect_server(self) -> asyncio.Server:
        """Bind the legacy redirect server on the previous default port."""
        assert self._legacy_redirect_runner is not None
        server_factory = self._legacy_redirect_runner.server
        assert server_factory is not None
        return await self.hass.loop.create_server(
            server_factory,
            self.server_host if self.server_host is not None else DEFAULT_BIND,
            SERVER_PORT,
        )

    async def _async_stop_legacy_redirect(self) -> None:
        """Stop the legacy redirect server and free its port."""
        server = self._legacy_redirect_server
        runner = self._legacy_redirect_runner
        # Drop the references up front: both the onboarding listener and the
        # stop event tear the redirect down, so a second call must not wait on
        # a teardown that is already in flight.
        self._legacy_redirect_server = None
        self._legacy_redirect_runner = None
        if server is not None:
            # Stop accepting new connections, but do not await wait_closed()
            # yet: it only returns once every open connection is done, and the
            # runner cleanup below is what actually closes them.
            server.close()
        if runner is not None:
            await runner.cleanup()
        if server is not None:
            await server.wait_closed()

    async def stop(self) -> None:
        """Stop the aiohttp server."""
        if self._ssl_reload_unsub is not None:
            self._ssl_reload_unsub()
            self._ssl_reload_unsub = None
        await self._async_stop_legacy_redirect()
        if self.supervisor_site is not None:
            await self.supervisor_site.stop()
            if self.supervisor_unix_socket_path is not None:
                try:
                    await self.hass.async_add_executor_job(
                        self.supervisor_unix_socket_path.unlink, True
                    )
                except OSError as err:
                    _LOGGER.warning(
                        "Could not remove Supervisor unix socket %s: %s",
                        self.supervisor_unix_socket_path,
                        err,
                    )
        if self._server is not None:
            # Only close (stop listening); do not await wait_closed() here.
            # Let runner.cleanup() terminate active connections.
            self._server.close()
        if self.runner is not None:
            await self.runner.cleanup()


class HassioHTTPConfigView(HomeAssistantView):
    """Expose the HTTP server configuration to Supervisor.

    Only reachable over the Supervisor Unix socket. It lets Supervisor pull its
    connection parameters (port, SSL) directly rather than depending on the
    hassio integration having pushed them via the options API first, which is
    racy during startup.
    """

    url = "/api/core/http_config"
    name = "api:core:http_config"

    @callback
    def get(self, request: web.Request) -> web.Response:
        """Return the HTTP server configuration."""
        if not is_supervisor_unix_socket_request(request):
            raise web.HTTPNotFound
        server: HomeAssistantHTTP = request.app[KEY_HASS].http
        return self.json(
            {
                "port": server.server_port,
                # The active SSL context, not the configured certificate: in
                # recovery mode the context can be None (both the configured and
                # emergency certificates failed) while a certificate is still
                # configured, so the listener actually serves plaintext.
                "ssl": server.context is not None,
                "ssl_peer_certificate": server.ssl_peer_certificate is not None,
                # The bind address(es). Supervisor decides whether it can reach
                # Core there or must skip probes that assume the container IP.
                "server_host": server.server_host or DEFAULT_BIND,
            }
        )
