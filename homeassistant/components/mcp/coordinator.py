"""Types for the Model Context Protocol integration."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
import datetime as dt
import logging
from typing import Any, cast, override

import httpx2

# mcp imports jsonschema lazily to validate tool results, and that import
# reads schema files from disk, so load it here in the import executor.
import jsonschema  # noqa: F401
from mcp import MCPError
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import (
    CallToolResult,
    InitializeResult,
    RequestParamsMeta,
    TextContent,
    ToolAnnotations,
)
import probatio

# Imported by name because the tests patch it on this module.
from probatio import from_openapi

from homeassistant.config_entries import SOURCE_HASSIO, ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import llm
from homeassistant.helpers.httpx_client import SERVER_SOFTWARE, USER_AGENT
from homeassistant.helpers.json import json_dumps_sorted
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.json import json_loads
from homeassistant.util.ssl import SSL_ALPN_HTTP11, SSLCipherList, client_context

from .auth import AuthenticateHeader
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = dt.timedelta(minutes=30)
TIMEOUT = 30
META_USER_ID = "io.home-assistant/user_id"

type TokenManager = Callable[[], Awaitable[str]]
type ModelContextProtocolConfigEntry = ConfigEntry[ModelContextProtocolCoordinator]


def static_token_manager(token: str) -> TokenManager:
    """Return a token manager for a token that does not expire."""

    async def token_manager() -> str:
        return token

    return token_manager


async def _raise_on_post_error(response: httpx2.Response) -> None:
    """Raise HTTPStatusError for error responses on POST requests."""
    if response.request.method == "POST":
        response.raise_for_status()


def _first_exception(err: ExceptionGroup) -> Exception:
    """Return the first leaf exception from a possibly nested ExceptionGroup."""
    exc: Exception = err
    while isinstance(exc, ExceptionGroup):
        exc = exc.exceptions[0]
    return exc


def create_mcp_httpx_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    """Create an httpx client for talking to an MCP server.

    The caller closes the client, so it cannot be one of the Home Assistant
    managed clients. Reuses the shared SSL context instead of loading
    certificates for every client.
    """
    kwargs: dict[str, Any] = {
        "timeout": timeout if timeout is not None else httpx2.Timeout(TIMEOUT, read=300)
    }
    return httpx2.AsyncClient(
        verify=client_context(SSLCipherList.PYTHON_DEFAULT, SSL_ALPN_HTTP11),
        follow_redirects=True,
        headers={USER_AGENT: SERVER_SOFTWARE, **(headers or {})},
        auth=auth,
        event_hooks={"response": [_raise_on_post_error]},
        **kwargs,
    )


@asynccontextmanager
async def mcp_client(
    hass: HomeAssistant,
    url: str,
    token_manager: TokenManager | None = None,
) -> AsyncGenerator[tuple[ClientSession, InitializeResult]]:
    """Create an MCP client.

    This is an asynccontext manager that exists to wrap other async context managers
    so that the coordinator has a single object to manage.
    """
    headers: dict[str, str] = {}
    if token_manager is not None:
        token = await token_manager()
        headers["Authorization"] = f"Bearer {token}"

    yielded = False
    try:
        async with (
            create_mcp_httpx_client(headers=headers) as http_client,
            streamable_http_client(url=url, http_client=http_client) as (
                read_stream,
                write_stream,
            ),
            ClientSession(read_stream, write_stream) as session,
        ):
            result = await session.initialize()
            yielded = True
            yield session, result
    except ExceptionGroup as streamable_err:
        main_error = _first_exception(streamable_err)
        # Method not Allowed or Not Found on the initial POST indicates this is
        # not a streamable HTTP server, but it may be an SSE server. This is
        # part of the MCP Transport backwards compatibility specification.
        if (
            not yielded
            and isinstance(main_error, httpx2.HTTPStatusError)
            and main_error.response.status_code in (404, 405)
        ):
            _LOGGER.debug(
                "Streamable HTTP client failed, attempting SSE client: %s", main_error
            )
            try:
                # pylint: disable-next=contextmanager-generator-missing-cleanup
                async with (
                    sse_client(
                        url=url,
                        headers=headers,
                        httpx_client_factory=create_mcp_httpx_client,
                    ) as streams,
                    ClientSession(*streams) as session,
                ):
                    result = await session.initialize()
                    yield session, result
            except ExceptionGroup as sse_err:
                _LOGGER.debug("Error creating SSE MCP client: %s", sse_err)
                raise _first_exception(sse_err) from sse_err
        else:
            _LOGGER.debug("Error creating MCP client: %s", streamable_err)
            raise main_error from streamable_err


def _tool_annotations(remote: ToolAnnotations | None) -> llm.ToolAnnotations:
    """Return the annotations the remote server declares for a tool.

    A hint the server leaves out keeps the conservative default.
    """
    if remote is None:
        return llm.ToolAnnotations()
    declared = {
        field: value
        for field, value in (
            ("read_only", remote.read_only_hint),
            ("destructive", remote.destructive_hint),
            ("idempotent", remote.idempotent_hint),
            ("open_world", remote.open_world_hint),
        )
        if value is not None
    }
    return llm.ToolAnnotations(**declared)


class ModelContextProtocolTool(llm.Tool):
    """A Tool exposed over the Model Context Protocol."""

    integration = DOMAIN

    def __init__(
        self,
        name: str,
        title: str | None,
        description: str | None,
        parameters: probatio.Schema,
        server_url: str,
        config_entry: ModelContextProtocolConfigEntry,
        token_manager: TokenManager | None = None,
        annotations: llm.ToolAnnotations = llm.ToolAnnotations(),
    ) -> None:
        """Initialize the tool."""
        self.name = name
        self.title = title
        self.description = description
        self.parameters = parameters
        self.annotations = annotations
        self.server_url = server_url
        self.config_entry = config_entry
        self.token_manager = token_manager

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Call the tool."""
        meta: RequestParamsMeta | None = None
        # Remote servers added by the user must not get a stable user identifier
        if (
            self.config_entry.source == SOURCE_HASSIO
            and llm_context.context
            and (user_id := llm_context.context.user_id)
        ):
            # mypy does not support the extra_items of this TypedDict (PEP 728)
            meta = cast(RequestParamsMeta, {META_USER_ID: user_id})
        try:
            async with asyncio.timeout(TIMEOUT):
                async with mcp_client(hass, self.server_url, self.token_manager) as (
                    session,
                    _,
                ):
                    result = await session.call_tool(
                        tool_input.tool_name, tool_input.tool_args, meta=meta
                    )
        except (TimeoutError, httpx2.TimeoutException) as error:
            _LOGGER.debug("Timeout when calling tool: %s", error)
            raise HomeAssistantError(f"Timeout when calling tool: {error}") from error
        except OAuth2TokenRequestReauthError as error:
            _LOGGER.debug("OAuth token request failed when calling tool: %s", error)
            self.config_entry.async_start_reauth(hass)
            raise ConfigEntryAuthFailed(
                "OAuth token request failed when calling tool"
            ) from error
        except httpx2.HTTPStatusError as error:
            _LOGGER.debug("Error when calling tool: %s", error)
            if error.response.status_code == 401:
                auth_header = AuthenticateHeader.from_header(
                    self.server_url, error.response
                )
                self.config_entry.async_start_reauth(
                    hass, data={"auth_header": auth_header}
                )
                raise ConfigEntryAuthFailed(
                    "The MCP server requires authentication"
                ) from error
            raise HomeAssistantError(f"Error when calling tool: {error}") from error
        except (httpx2.HTTPError, MCPError) as error:
            _LOGGER.debug(
                "Error communicating with MCP server when calling tool: %s", error
            )
            raise HomeAssistantError(
                f"Error communicating with MCP server when calling tool: {error}"
            ) from error
        return llm.ToolResult(
            data=_tool_result_data(result), error=bool(result.is_error)
        )


def _tool_result_data(result: CallToolResult) -> dict[str, Any]:
    """Return the tool result data without text that repeats the structured content.

    MCP servers that return structuredContent also return it serialized as JSON
    in a text block, so the model would otherwise receive the same data twice.
    """
    data = result.model_dump(by_alias=True, exclude_unset=True, exclude_none=True)
    if result.structured_content is None:
        return data
    data["content"] = [
        dumped
        for block, dumped in zip(result.content, data["content"], strict=True)
        if not _repeats_structured_content(block, result.structured_content)
    ]
    return data


def _repeats_structured_content(block: Any, structured_content: Any) -> bool:
    """Return True if a content block is the structured content as JSON text."""
    if not isinstance(block, TextContent):
        return False
    try:
        return json_dumps_sorted(json_loads(block.text)) == json_dumps_sorted(
            structured_content
        )
    except TypeError, ValueError:
        return False


class ModelContextProtocolCoordinator(DataUpdateCoordinator[list[llm.Tool]]):
    """Define an object to hold MCP data."""

    config_entry: ModelContextProtocolConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ModelContextProtocolConfigEntry,
        token_manager: TokenManager | None = None,
    ) -> None:
        """Initialize ModelContextProtocolCoordinator."""
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=UPDATE_INTERVAL,
        )
        self.token_manager = token_manager
        self.server_info: InitializeResult | None = None

    @override
    async def _async_update_data(self) -> list[llm.Tool]:
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            async with asyncio.timeout(TIMEOUT):
                async with mcp_client(
                    self.hass, self.config_entry.data[CONF_URL], self.token_manager
                ) as (session, server_info):
                    result = await session.list_tools()
        except (TimeoutError, httpx2.TimeoutException) as error:
            _LOGGER.debug("Timeout when listing tools: %s", error)
            raise UpdateFailed(f"Timeout when listing tools: {error}") from error
        except OAuth2TokenRequestReauthError as error:
            _LOGGER.debug("OAuth token request failed: %s", error)
            raise ConfigEntryAuthFailed("OAuth token request failed") from error
        except httpx2.HTTPStatusError as error:
            _LOGGER.debug("Error communicating with API: %s", error)
            if error.response.status_code == 401:
                auth_header = AuthenticateHeader.from_header(
                    self.config_entry.data[CONF_URL], error.response
                )
                self.config_entry.async_start_reauth(
                    self.hass, data={"auth_header": auth_header}
                )
                raise ConfigEntryAuthFailed(
                    "The MCP server requires authentication"
                ) from error
            raise UpdateFailed(f"Error communicating with API: {error}") from error
        except (httpx2.HTTPError, MCPError) as err:
            _LOGGER.debug("Error communicating with API: %s", err)
            raise UpdateFailed(f"Error communicating with API: {err}") from err

        _LOGGER.debug("Received tools: %s", result.tools)
        self.server_info = server_info
        tools: list[llm.Tool] = []
        for tool in result.tools:
            try:
                parameters = from_openapi(tool.input_schema)
            except Exception as err:
                raise UpdateFailed(
                    f"Error converting schema {err}: {tool.input_schema}"
                ) from err
            tools.append(
                ModelContextProtocolTool(
                    tool.name,
                    tool.title,
                    tool.description,
                    parameters,
                    self.config_entry.data[CONF_URL],
                    self.config_entry,
                    self.token_manager,
                    _tool_annotations(tool.annotations),
                )
            )
        return tools
