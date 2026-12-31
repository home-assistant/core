"""Config flow for the Model Context Protocol integration."""

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import logging
from typing import Any, cast, override

import httpx2
from mcp import MCPError
import probatio
from yarl import URL

from homeassistant.components.application_credentials import AuthorizationServer
from homeassistant.config_entries import (
    SOURCE_HASSIO,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_API_TOKEN, CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    OAuth2TokenRequestBaseError,
    OAuth2TokenRequestReauthError,
    UnknownImplementationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2FlowHandler,
    async_get_implementations,
)
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from . import _create_token_manager, async_get_config_entry_implementation
from .application_credentials import authorization_server_context
from .auth import AuthenticateHeader, canonical_resource_uri
from .const import (
    CONF_AUTHORIZATION_URL,
    CONF_SCOPE,
    CONF_SERVER_NAME,
    CONF_SLUG,
    CONF_TOKEN_URL,
    DOMAIN,
)
from .coordinator import (
    TIMEOUT,
    TokenManager,
    create_mcp_httpx_client,
    mcp_client,
    static_token_manager,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): str,
    }
)

OAUTH_PROTECTED_RESOURCE_ENDPOINT = "/.well-known/oauth-protected-resource"

# Config entry keys permitted when the origin changes during reconfigure.
RECONF_ALLOWED_KEYS = {CONF_URL, CONF_SLUG, CONF_SERVER_NAME}


@dataclass
class ResourceMetadata:
    """Class to hold protected resource metadata defined in rfc9728."""

    authorization_servers: list[str]
    """List of authorization server URLs."""

    supported_scopes: list[str] | None = None
    """List of supported scopes."""


# OAuth server discovery endpoint for rfc8414
OAUTH_DISCOVERY_ENDPOINT = ".well-known/oauth-authorization-server"
MCP_DISCOVERY_HEADERS = {
    "MCP-Protocol-Version": "2025-03-26",
}

EXAMPLE_URL = "http://example/mcp"


@dataclass
class OAuthConfig:
    """Class to hold OAuth configuration."""

    authorization_server: AuthorizationServer
    scopes: list[str] | None = None


async def async_discover_authorization_server(
    hass: HomeAssistant, auth_server_url: str
) -> OAuthConfig:
    """Perform OAuth 2.0 Authorization Server Metadata discovery as per RFC8414."""
    parsed_url = URL(auth_server_url)
    urls_to_try = [
        str(parsed_url.with_path(path))
        for path in _authorization_server_discovery_paths(parsed_url)
    ]
    # The first successful response follows the discovery priority order.
    # A 404 from every URL falls back to the default paths.
    try:
        response = (await _async_fetch_any(hass, urls_to_try))[0]
    except NotFoundError:
        _LOGGER.info("Authorization Server Metadata not found, using default paths")
        return OAuthConfig(
            authorization_server=AuthorizationServer(
                authorize_url=str(parsed_url.with_path("/authorize")),
                token_url=str(parsed_url.with_path("/token")),
            )
        )

    data = response.json()
    authorize_url = data["authorization_endpoint"]
    token_url = data["token_endpoint"]
    if authorize_url.startswith("/"):
        authorize_url = str(parsed_url.with_path(authorize_url))
    if token_url.startswith("/"):
        token_url = str(parsed_url.with_path(token_url))
    # We have no way to know the minimum set of scopes needed, so request
    # all of them and let the user limit during the authorization step.
    scopes = data.get("scopes_supported")
    return OAuthConfig(
        authorization_server=AuthorizationServer(
            authorize_url=authorize_url,
            token_url=token_url,
        ),
        scopes=scopes,
    )


async def validate_input(
    hass: HomeAssistant, data: dict[str, Any], token_manager: TokenManager | None = None
) -> dict[str, Any]:
    """Validate the user input and connect to the MCP server."""
    url = data[CONF_URL]
    try:
        cv.url(url)  # Cannot be added to schema directly
    except probatio.Invalid as error:
        raise InvalidUrl from error
    try:
        async with asyncio.timeout(TIMEOUT):
            async with mcp_client(hass, url, token_manager=token_manager) as (
                _session,
                response,
            ):
                if not response.capabilities.tools:
                    raise MissingCapabilities(
                        f"MCP Server {url} does not support 'Tools' capability"
                    )
                return {
                    "title": response.server_info.title or response.server_info.name
                }
    except (httpx2.TimeoutException, TimeoutError) as error:
        _LOGGER.info("Timeout connecting to MCP server: %s", error)
        raise TimeoutConnectError from error
    except httpx2.HTTPStatusError as error:
        _LOGGER.info("Cannot connect to MCP server: %s", error)
        if error.response.status_code == 401:
            auth_header = AuthenticateHeader.from_header(url, error.response)
            raise InvalidAuth(auth_header) from error
        raise CannotConnect from error
    except (httpx2.HTTPError, MCPError) as error:
        _LOGGER.info("Cannot connect to MCP server: %s", error)
        raise CannotConnect from error


class ModelContextProtocolConfigFlow(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Handle a config flow for Model Context Protocol."""

    VERSION = 1
    DOMAIN = DOMAIN
    logger = _LOGGER

    def __init__(self) -> None:
        """Initialize the config flow."""
        super().__init__()
        self.data: dict[str, Any] = {}
        self.oauth_config: OAuthConfig | None = None
        self.auth_header: AuthenticateHeader | None = None
        self.addon_name: str = ""

    async def _async_validate_input(
        self,
        errors: dict[str, str],
        user_input: dict[str, Any],
        token_manager: TokenManager | None = None,
    ) -> dict[str, Any] | None:
        """Validate the user input, mapping failures to form errors.

        Returns server info on success, None when a form error was set.
        Flow-move exceptions propagate to the caller.
        """
        try:
            return await validate_input(self.hass, user_input, token_manager)
        except InvalidUrl:
            errors[CONF_URL] = "invalid_url"
        except TimeoutConnectError:
            errors["base"] = "timeout_connect"
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except OAuth2TokenRequestReauthError:
            errors["base"] = "invalid_auth"
        except OAuth2TokenRequestBaseError:
            errors["base"] = "cannot_connect"
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        info: dict[str, Any] | None = None
        if user_input is not None:
            try:
                info = await self._async_validate_input(errors, user_input)
            except InvalidAuth as err:
                self.auth_header = err.metadata
                self.data[CONF_URL] = user_input[CONF_URL]
                return await self.async_step_auth_discovery()
            except MissingCapabilities:
                return self.async_abort(reason="missing_capabilities")
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            if info is not None:
                self._async_abort_entries_match({CONF_URL: user_input[CONF_URL]})
                return self.async_create_entry(title=info["title"], data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"example_url": EXAMPLE_URL},
        )

    @override
    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """Handle discovery of an MCP server provided by an app."""
        url = discovery_info.config.get(CONF_URL)
        try:
            # An unparsable URL, such as an unmatched IPv6 bracket, raises ValueError
            url = cv.url(url)
        except probatio.Invalid, ValueError:
            _LOGGER.debug(
                "Ignoring discovery from app %s with invalid URL: %s",
                discovery_info.slug,
                url,
            )
            return self.async_abort(reason="invalid_discovery_info")

        updates = {CONF_URL: url}
        # Stored apart from the OAuth token dict, which uses CONF_TOKEN
        if token := discovery_info.config.get(CONF_TOKEN):
            updates[CONF_API_TOKEN] = token

        entry = await self.async_set_unique_id(discovery_info.uuid)
        if entry is None:
            # A discovery gets a new uuid when its app removes and sends it again
            for app_entry in self._async_current_entries(include_ignore=False):
                if app_entry.data.get(CONF_SLUG) == discovery_info.slug:
                    self.hass.config_entries.async_update_entry(
                        app_entry, unique_id=discovery_info.uuid
                    )
                    entry = app_entry
                    break
        # The unique ID check below only reloads loaded entries or ones waiting
        # to retry, so a setup that fails on the old token would never retry
        if (
            entry is not None
            and entry.state
            in (ConfigEntryState.SETUP_ERROR, ConfigEntryState.SETUP_IN_PROGRESS)
            and self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **updates}
            )
        ):
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        self._abort_if_unique_id_configured(updates=updates)
        self._async_abort_entries_match({CONF_URL: url})
        self.data.update(updates)
        self.data[CONF_SLUG] = discovery_info.slug
        self.addon_name = discovery_info.name
        self.context["title_placeholders"] = {"name": self.addon_name}
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the MCP server provided by an app."""
        if user_input is None:
            return self.async_show_form(
                step_id="hassio_confirm",
                description_placeholders={"addon": self.addon_name},
            )

        token_manager = None
        if CONF_API_TOKEN in self.data:
            token_manager = static_token_manager(self.data[CONF_API_TOKEN])
        try:
            info = await validate_input(self.hass, self.data, token_manager)
        except TimeoutConnectError:
            return self.async_abort(reason="timeout_connect")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except InvalidAuth as err:
            self.auth_header = err.metadata
            return await self.async_step_auth_discovery()
        except MissingCapabilities:
            return self.async_abort(reason="missing_capabilities")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        return self.async_create_entry(title=info["title"], data=self.data)

    async def async_step_auth_discovery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the OAuth server discovery step.

        Since this OAuth server requires authentication, this step will attempt
        to find the OAuth metadata then run the OAuth authentication flow.
        """
        resource_metadata: ResourceMetadata | None = None
        try:
            if self.auth_header:
                _LOGGER.debug(
                    "Resource metadata discovery from header: %s", self.auth_header
                )
                resource_metadata = await async_discover_protected_resource(
                    self.hass,
                    self.auth_header.resource_metadata_url,
                    self.data[CONF_URL],
                )
                _LOGGER.debug("Protected resource metadata: %s", resource_metadata)
                oauth_config = await async_discover_authorization_server(
                    self.hass,
                    # Use the first authorization server from the
                    # resource metadata as it is the most common to
                    # have only one and there is not a defined
                    # strategy.
                    resource_metadata.authorization_servers[0],
                )
            else:
                _LOGGER.debug(
                    "Discovering authorization server without"
                    " protected resource metadata"
                )
                oauth_config = await async_discover_authorization_server(
                    self.hass,
                    self.data[CONF_URL],
                )
        except TimeoutConnectError:
            return self.async_abort(reason="timeout_connect")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")
        else:
            _LOGGER.info("OAuth configuration: %s", oauth_config)
            self.oauth_config = oauth_config
            self.data.update(
                {
                    CONF_AUTHORIZATION_URL: (
                        oauth_config.authorization_server.authorize_url
                    ),
                    CONF_TOKEN_URL: oauth_config.authorization_server.token_url,
                    CONF_SCOPE: _select_scopes(
                        self.auth_header, oauth_config, resource_metadata
                    ),
                }
            )
            return await self.async_step_credentials_choice()

    def authorization_server(self) -> AuthorizationServer:
        """Return the authorization server provided by the MCP server."""
        return AuthorizationServer(
            self.data[CONF_AUTHORIZATION_URL],
            self.data[CONF_TOKEN_URL],
        )

    @property
    @override
    def extra_authorize_data(self) -> dict:
        """Extra data that needs to be appended to the authorize url."""
        data = {
            # Add params to ensure we get back a refresh token
            "access_type": "offline",
            "prompt": "consent",
        }
        if self.data and (scopes := self.data[CONF_SCOPE]) is not None:
            data[CONF_SCOPE] = " ".join(scopes)
        data.update(super().extra_authorize_data)
        return data

    async def async_step_credentials_choice(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step to ask they user if they would like to add credentials.

        This is needed since we can't automatically assume existing credentials
        should be used given they may be for another existing server.
        """
        with authorization_server_context(
            self.authorization_server(), self.data[CONF_URL]
        ):
            if not await async_get_implementations(self.hass, self.DOMAIN):
                return await self.async_step_new_credentials()
            return self.async_show_menu(
                step_id="credentials_choice",
                menu_options=["pick_implementation", "new_credentials"],
            )

    async def async_step_new_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step to take the frontend flow to enter new credentials."""
        return self.async_abort(reason="missing_credentials")

    @override
    async def async_step_pick_implementation(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the pick implementation step.

        This exists to dynamically set application credentials Authorization Server
        based on the values form the OAuth discovery step.
        """
        with authorization_server_context(
            self.authorization_server(), self.data[CONF_URL]
        ):
            return await super().async_step_pick_implementation(user_input)

    @override
    async def async_oauth_create_entry(self, data: dict) -> ConfigFlowResult:
        """Create an entry for the flow.

        Ok to override if you want to fetch extra info or even add another step.
        """
        config_entry_data = {
            **self.data,
            **data,
        }

        async def token_manager() -> str:
            return cast(str, data[CONF_TOKEN][CONF_ACCESS_TOKEN])

        try:
            info = await validate_input(self.hass, config_entry_data, token_manager)
        except TimeoutConnectError:
            return self.async_abort(reason="timeout_connect")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except MissingCapabilities:
            return self.async_abort(reason="missing_capabilities")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data=config_entry_data
            )
        if self.source == SOURCE_RECONFIGURE:
            self._async_abort_entries_match({CONF_URL: config_entry_data[CONF_URL]})
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(), data_updates=config_entry_data
            )
        return self.async_create_entry(
            title=info["title"],
            data=config_entry_data,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the MCP server URL."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        info: dict[str, Any] | None = None
        if user_input is not None:
            # Reject URL changes of supervisor controlled servers
            if entry.source == SOURCE_HASSIO and (
                user_input[CONF_URL] != entry.data[CONF_URL]
            ):
                return self.async_abort(reason="app_entry_url_change_not_supported")
            try:
                origin_changed = (
                    URL(user_input[CONF_URL]).origin()
                    != URL(entry.data[CONF_URL]).origin()
                )
            except ValueError:
                # An unparsable URL is reported as invalid_url below
                origin_changed = False

            # Fail to reconfigure if the origin changed and the config entry contains any authorization data
            if origin_changed and not entry.data.keys() <= RECONF_ALLOWED_KEYS:
                return self.async_abort(reason="origin_change_not_supported")

            try:
                token_manager = await _create_token_manager(self.hass, entry)
                info = await self._async_validate_input(
                    errors, user_input, token_manager
                )
            except InvalidAuth as err:
                self.auth_header = err.metadata
                self.data[CONF_URL] = user_input[CONF_URL]
                return await self.async_step_auth_discovery()
            except ConfigEntryNotReady, UnknownImplementationError:
                return self.async_abort(reason="oauth2_implementation_unavailable")
            except MissingCapabilities:
                return self.async_abort(reason="missing_capabilities")
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            if info is not None:
                self._async_abort_entries_match({CONF_URL: user_input[CONF_URL]})
                return self.async_update_reload_and_abort(
                    entry,
                    title=info["title"],
                    data_updates={CONF_URL: user_input[CONF_URL]},
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input or entry.data
            ),
            errors=errors,
            description_placeholders={"example_url": EXAMPLE_URL},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        if entry_data and "auth_header" in entry_data:
            self.auth_header = entry_data["auth_header"]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: Mapping[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauth dialog."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        config_entry = self._get_reauth_entry()
        self.data = {**config_entry.data}
        if "auth_implementation" not in self.data:
            # For entries configured without authentication (no-auth), any authentication
            # failure (from a tool call or coordinator update) requires upgrading to OAuth.
            # We bypass validate_input connection handshake (which might succeed if the server
            # doesn't restrict the connection handshake itself) and proceed directly to OAuth discovery.
            return await self.async_step_auth_discovery()

        try:
            self.flow_impl = await async_get_config_entry_implementation(  # type: ignore[assignment]
                self.hass, config_entry
            )
        except UnknownImplementationError:
            # The credentials were removed, let the user pick or create new ones
            return await self.async_step_auth_discovery()
        return await self.async_step_auth()


async def _async_fetch_any(
    hass: HomeAssistant,
    urls: Iterable[str],
) -> list[httpx2.Response]:
    """Fetch URLs and return each successful response, in request order.

    Per-URL failures stay here. A 404 is ignored when another URL succeeds.
    When none succeed, a transport or HTTP error is raised ahead of a 404.
    """

    async def fetch(url: str) -> httpx2.Response:
        _LOGGER.debug("Fetching URL %s", url)
        try:
            async with create_mcp_httpx_client(
                timeout=httpx2.Timeout(TIMEOUT)
            ) as client:
                response = await client.get(url)
                response.raise_for_status()
                return response
        except httpx2.TimeoutException as error:
            _LOGGER.debug("Timeout fetching URL %s: %s", url, error)
            raise TimeoutConnectError from error
        except httpx2.HTTPStatusError as error:
            _LOGGER.debug("Server error for URL %s: %s", url, error)
            if error.response.status_code == 404:
                raise NotFoundError from error
            raise CannotConnect from error
        except httpx2.HTTPError as error:
            _LOGGER.debug("Cannot fetch URL %s: %s", url, error)
            raise CannotConnect from error

    url_list = list(urls)
    tasks = [asyncio.create_task(fetch(url)) for url in url_list]
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        for task in tasks:
            task.cancel()

    if responses := [r for r in results if isinstance(r, httpx2.Response)]:
        return responses
    not_found = False
    transport_error: TimeoutConnectError | CannotConnect | None = None
    other_error: Exception | None = None
    for result in results:
        if isinstance(result, NotFoundError):
            _LOGGER.debug("Fetch failed: %s", result)
            not_found = True
        elif isinstance(result, (TimeoutConnectError, CannotConnect)):
            _LOGGER.debug("Fetch failed: %s", result)
            if transport_error is None:
                transport_error = result
        elif isinstance(result, Exception):
            _LOGGER.debug("Fetch failed: %s", result)
            if other_error is None:
                other_error = result
        else:
            _LOGGER.warning("Unexpected fetch result: %s", type(result).__name__)
    # A 404 is not the failure when another URL had a transport error.
    if transport_error is not None:
        raise transport_error
    if not_found:
        raise NotFoundError("No responses received from any URL")
    raise other_error or CannotConnect("No responses received from any URL")


def _matches_resource(resource: Any, mcp_server_url: str) -> bool:
    """Return whether a protected resource metadata value matches the server URL."""
    if not isinstance(resource, str):
        return False
    try:
        parsed_resource = URL(resource)
        canonical_resource = canonical_resource_uri(resource)
    except ValueError:
        return False
    return (
        not parsed_resource.fragment
        and canonical_resource == canonical_resource_uri(mcp_server_url)
    )


def _resource_metadata_from_response(
    response: httpx2.Response, mcp_server_url: str
) -> ResourceMetadata | None:
    """Build resource metadata when the document describes this MCP server."""
    try:
        data = response.json()
    except ValueError:
        return None
    if (
        isinstance(data, dict)
        and (authorization_servers := data.get("authorization_servers"))
        and isinstance(authorization_servers, list)
        and _matches_resource(data.get("resource"), mcp_server_url)
    ):
        return ResourceMetadata(
            authorization_servers=authorization_servers,
            supported_scopes=data.get("scopes_supported"),
        )
    _LOGGER.debug("Ignoring OAuth resource metadata from %s", response.url)
    return None


async def async_discover_protected_resource(
    hass: HomeAssistant,
    auth_url: str,
    mcp_server_url: str,
) -> ResourceMetadata:
    """Discover the OAuth configuration for a protected resource.

    This is for MCP spec version 2025-11-25+. It implements the
    functionality in the MCP spec for discovery. We use the information
    from the WWW-Authenticate header to fetch the resource metadata
    implementing RFC9728.

    The WWW-Authenticate resource_metadata URL is tried first. For
    https://example.com/public/mcp the fallbacks are:
    - https://example.com/.well-known/oauth-protected-resource/public/mcp
    - https://example.com/.well-known/oauth-protected-resource

    A document whose resource is not this MCP server is skipped, so a root
    document for another path cannot win ahead of the header URL.
    """
    parsed_url = URL(mcp_server_url)
    # Ordered so the header URL is tried first, without duplicates.
    urls_to_try = dict.fromkeys(
        [
            auth_url,
            str(
                parsed_url.with_path(
                    f"{OAUTH_PROTECTED_RESOURCE_ENDPOINT}{parsed_url.path}"
                )
            ),
            str(parsed_url.with_path(OAUTH_PROTECTED_RESOURCE_ENDPOINT)),
        ]
    )

    for response in await _async_fetch_any(hass, urls_to_try):
        if (
            metadata := _resource_metadata_from_response(response, mcp_server_url)
        ) is not None:
            return metadata
    _LOGGER.error("Invalid OAuth resource metadata for %s", mcp_server_url)
    raise CannotConnect("OAuth resource metadata is invalid")


def _authorization_server_discovery_paths(auth_server_url: URL) -> list[str]:
    """Return the list of paths to try for OAuth server discovery.

    For an auth server url with path components, e.g., https://auth.example.com/tenant1
    clients try endpoints in the following priority order:
    - OAuth 2.0 Authorization Server Metadata with path insertion:
      https://auth.example.com/.well-known/oauth-authorization-server/tenant1
    - OpenID Connect Discovery 1.0 with path insertion:
        https://auth.example.com/.well-known/openid-configuration/tenant1
    - OpenID Connect Discovery 1.0 path appending:
        https://auth.example.com/tenant1/.well-known/openid-configuration

    For an auth server url without path components, e.g., https://auth.example.com
    clients try:
    - OAuth 2.0 Authorization Server Metadata:
        https://auth.example.com/.well-known/oauth-authorization-server
    - OpenID Connect Discovery 1.0:
        https://auth.example.com/.well-known/openid-configuration
    """
    if auth_server_url.path and auth_server_url.path != "/":
        return [
            f"/.well-known/oauth-authorization-server{auth_server_url.path}",
            f"/.well-known/openid-configuration{auth_server_url.path}",
            f"{auth_server_url.path}/.well-known/openid-configuration",
        ]
    return [
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
    ]


def _select_scopes(
    auth_header: AuthenticateHeader | None,
    oauth_config: OAuthConfig,
    resource_metadata: ResourceMetadata | None,
) -> list[str] | None:
    """Select OAuth scopes based on the MCP spec scope selection strategy.

    This follows the MCP spec strategy of preferring first the authenticate header,
    then the protected resource metadata, then finally the default scopes from
    the OAuth discovery.
    """
    if auth_header and auth_header.scopes:
        return auth_header.scopes
    if resource_metadata and resource_metadata.supported_scopes:
        return resource_metadata.supported_scopes
    return oauth_config.scopes


class InvalidUrl(HomeAssistantError):
    """Error to indicate the URL format is invalid."""


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class TimeoutConnectError(HomeAssistantError):
    """Error to indicate we cannot connect."""


class NotFoundError(CannotConnect):
    """Error to indicate the resource was not found."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""

    def __init__(self, metadata: AuthenticateHeader | None = None) -> None:
        """Initialize the error."""
        super().__init__()
        self.metadata = metadata


class MissingCapabilities(HomeAssistantError):
    """Error to indicate that the MCP server is missing required capabilities."""
