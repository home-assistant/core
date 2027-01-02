"""Model Context Protocol transport protocol for Streamable HTTP and SSE.

This registers HTTP endpoints that support the Streamable HTTP protocol as
well as the older SSE as a transport layer.

The Streamable HTTP protocol uses these HTTP endpoints:

- /api/mcp: The Streamable HTTP endpoint currently implements the
  stateless protocol for simplicity. This receives client requests and
  sends them to the MCP server, then waits for a response to send back to
  the client. This serves the configured LLM APIs and requires admin access
  when the config entry is configured to require it.
- /api/mcp/<API ID>: The same Streamable HTTP endpoint, but exposing a
  specific LLM API selected by its ID. These endpoints require admin access,
  except for the Assist API.

The older SSE protocol has two HTTP endpoints:

- /mcp_server/sse: The SSE endpoint that is used to establish a session
  with the client and glue to the MCP server. This is used to push responses
  to the client.
- /mcp_server/messages: The endpoint that is used by the client to send
  POST requests with new requests for the MCP server. The request contains
  a session identifier. The response to the client is passed over the SSE
  session started on the other endpoint.

See https://modelcontextprotocol.io/docs/concepts/transports
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
import logging
from typing import Any, get_args

from aiohttp import web
from aiohttp.web_exceptions import HTTPBadRequest, HTTPForbidden, HTTPNotFound
from aiohttp_sse import sse_response
import anyio
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp import JSONRPCRequest, types
from mcp.server import InitializationOptions, Server
from mcp.server.runner import Connection, TransportContext, serve_connection
from mcp.server.streamable_http import (
    DEFAULT_NEGOTIATED_VERSION,
    MCP_PROTOCOL_VERSION_HEADER,
)
from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
from mcp.shared.message import ServerMessageMetadata, SessionMessage
import pydantic

from homeassistant.components import conversation
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.const import (
    CONF_LLM_HASS_API,
    CONTENT_TYPE_JSON,
    HTTP_HEADER_HA_DEVICE_ID,
)
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import llm

from .const import CONF_ALL_LLM_APIS, CONF_READ_ONLY, CONF_REQUIRE_ADMIN, DOMAIN
from .server import create_server
from .session import Session
from .types import MCPRequestContext, MCPServerConfigEntry

_LOGGER = logging.getLogger(__name__)

# Streamable HTTP endpoint
STREAMABLE_API = "/api/mcp"
TIMEOUT = 60  # Seconds

KNOWN_MCP_METHODS: frozenset[str] = frozenset(
    req_cls.model_fields["method"].default
    for req_cls in get_args(types.ClientRequest)
    if "method" in req_cls.model_fields
)
JSONRPC_MESSAGE_ADAPTER: pydantic.TypeAdapter[types.JSONRPCMessage] = (
    pydantic.TypeAdapter(types.JSONRPCMessage)
)

# Legacy SSE endpoint
SSE_API = f"/{DOMAIN}/sse"
MESSAGES_API = f"/{DOMAIN}/messages/{{session_id}}"


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the websocket API."""
    hass.http.register_view(ModelContextProtocolSSEView())
    hass.http.register_view(ModelContextProtocolMessagesView())
    hass.http.register_view(ModelContextProtocolStreamableView())
    hass.http.register_view(ModelContextProtocolStreamableApiView())


def async_get_config_entry(hass: HomeAssistant) -> MCPServerConfigEntry:
    """Get the first enabled MCP server config entry.

    The ConfigEntry contains a reference to the actual MCP server used to
    serve the Model Context Protocol.

    Will raise an HTTP error if the expected configuration is not present.
    """
    config_entries: list[MCPServerConfigEntry] = (
        hass.config_entries.async_loaded_entries(DOMAIN)
    )
    if not config_entries:
        raise HTTPNotFound(text="Model Context Protocol server is not configured")
    if len(config_entries) > 1:
        raise HTTPNotFound(text="Found multiple Model Context Protocol configurations")
    return config_entries[0]


def _entry_llm_api_ids(
    hass: HomeAssistant, entry: MCPServerConfigEntry
) -> str | list[str]:
    """Return the LLM APIs served by the config entry."""
    if entry.data[CONF_ALL_LLM_APIS]:
        return [api.id for api in llm.async_get_apis(hass)]
    api_ids: str | list[str] = entry.data[CONF_LLM_HASS_API]
    return api_ids


def _validate_admin(request: web.Request, entry: MCPServerConfigEntry) -> None:
    """Verify the user may use the endpoints serving the configured LLM APIs."""
    if entry.data[CONF_REQUIRE_ADMIN] and not request["hass_user"].is_admin:
        raise HTTPForbidden


@dataclass
class Streams:
    """Pairs of streams for MCP server communication."""

    # The MCP server reads from the read stream. The HTTP handler receives
    # incoming client messages and writes the to the read_stream_writer.
    read_stream: MemoryObjectReceiveStream[SessionMessage | Exception]
    read_stream_writer: MemoryObjectSendStream[SessionMessage | Exception]

    # The MCP server writes to the write stream. The HTTP handler reads from
    # the write stream and sends messages to the client.
    write_stream: MemoryObjectSendStream[SessionMessage]
    write_stream_reader: MemoryObjectReceiveStream[SessionMessage]

    async def aclose(self) -> None:
        """Close open memory streams."""
        await self.read_stream.aclose()
        await self.read_stream_writer.aclose()
        await self.write_stream.aclose()
        await self.write_stream_reader.aclose()


@asynccontextmanager
async def create_streams() -> AsyncGenerator[Streams]:
    """Create a new pair of streams for MCP server communication."""
    read_stream: MemoryObjectReceiveStream[SessionMessage | Exception]
    read_stream_writer: MemoryObjectSendStream[SessionMessage | Exception]
    write_stream: MemoryObjectSendStream[SessionMessage]
    write_stream_reader: MemoryObjectReceiveStream[SessionMessage]

    read_stream_writer, read_stream = anyio.create_memory_object_stream(0)
    write_stream, write_stream_reader = anyio.create_memory_object_stream(0)
    streams = Streams(
        read_stream=read_stream,
        read_stream_writer=read_stream_writer,
        write_stream=write_stream,
        write_stream_reader=write_stream_reader,
    )
    try:
        yield streams
    finally:
        await streams.aclose()


async def create_mcp_server(
    request: web.Request,
    context: Context,
    llm_api_id: str | list[str],
    read_only: bool,
) -> tuple[Server, InitializationOptions]:
    """Initialize the MCP server to ensure it's ready to handle requests."""
    hass = request.app[KEY_HASS]
    llm_context = llm.LLMContext(
        platform=DOMAIN,
        context=context,
        language="*",
        assistant=conversation.DOMAIN,
        device_id=None,
    )
    server = await create_server(
        hass, llm_api_id, llm_context, read_only, str(request.url.origin())
    )
    options = await hass.async_add_executor_job(
        server.create_initialization_options  # Reads package for version info
    )
    return server, options


class ModelContextProtocolSSEView(HomeAssistantView):
    """Model Context Protocol SSE endpoint."""

    name = f"{DOMAIN}:sse"
    url = SSE_API

    async def get(self, request: web.Request) -> web.StreamResponse:
        """Process SSE messages for the Model Context Protocol.

        This is a long running request for the lifetime of the client session
        and is the primary transport layer between the client and server.

        Pairs of buffered streams act as a bridge between the transport protocol
        (SSE over HTTP views) and the Model Context Protocol. The MCP SDK
        manages all protocol details and invokes commands on our MCP server.
        """
        hass = request.app[KEY_HASS]
        entry = async_get_config_entry(hass)
        _validate_admin(request, entry)
        session_manager = entry.runtime_data

        server, options = await create_mcp_server(
            request,
            self.context(request),
            _entry_llm_api_ids(hass, entry),
            entry.data[CONF_READ_ONLY],
        )

        async with (
            create_streams() as streams,
            sse_response(request) as response,
            session_manager.create(Session(streams.read_stream_writer)) as session_id,
        ):
            session_uri = MESSAGES_API.format(session_id=session_id)
            _LOGGER.debug("Sending SSE endpoint: %s", session_uri)
            await response.send(session_uri, event="endpoint")

            async def sse_reader() -> None:
                """Forward MCP server responses to the client."""
                async for session_message in streams.write_stream_reader:
                    _LOGGER.debug("Sending SSE message: %s", session_message)
                    await response.send(
                        session_message.message.model_dump_json(
                            by_alias=True, exclude_none=True
                        ),
                        event="message",
                    )

            async with anyio.create_task_group() as tg:
                tg.start_soon(sse_reader)
                await server.run(streams.read_stream, streams.write_stream, options)

            return response


class ModelContextProtocolMessagesView(HomeAssistantView):
    """Model Context Protocol messages endpoint."""

    name = f"{DOMAIN}:messages"
    url = MESSAGES_API

    async def post(
        self,
        request: web.Request,
        session_id: str,
    ) -> web.StreamResponse:
        """Process incoming messages for the Model Context Protocol.

        The request passes a session ID which is used to identify the original
        SSE connection. This view parses incoming messages from the transport
        layer then writes them to the MCP server stream for the session.
        """
        hass = request.app[KEY_HASS]
        config_entry = async_get_config_entry(hass)
        _validate_admin(request, config_entry)

        session_manager = config_entry.runtime_data
        if (session := session_manager.get(session_id)) is None:
            _LOGGER.info("Could not find session ID: '%s'", session_id)
            raise HTTPNotFound(text=f"Could not find session ID '{session_id}'")

        json_data = await request.json()
        try:
            message = JSONRPC_MESSAGE_ADAPTER.validate_python(json_data)
        except ValueError as err:
            _LOGGER.info("Failed to parse message: %s", err)
            raise HTTPBadRequest(text="Could not parse message") from err

        _LOGGER.debug("Received client message: %s", message)
        await session.read_stream_writer.send(
            SessionMessage(
                message,
                ServerMessageMetadata(
                    request_context=MCPRequestContext(
                        device_id=request.headers.get(HTTP_HEADER_HA_DEVICE_ID)
                    )
                ),
            )
        )
        return web.Response(status=200)


def _recover_request_id(json_data: Any) -> types.RequestId | None:
    """Return the ID of a request that is not a valid JSON-RPC message."""
    if (
        isinstance(json_data, dict)
        and "method" in json_data
        and isinstance(request_id := json_data.get("id"), str | int)
        and not isinstance(request_id, bool)
    ):
        return request_id
    return None


def _jsonrpc_error_response(
    code: int, message: str, request_id: types.RequestId | None
) -> web.Response:
    """Return a JSON-RPC error for a request body that could not be read."""
    error_response = types.JSONRPCError(
        jsonrpc="2.0",
        id=request_id,
        error=types.ErrorData(code=code, message=message),
    )
    return web.json_response(
        # The ID is null when it could not be recovered
        data=error_response.model_dump(by_alias=True, exclude_unset=True),
        status=HTTPStatus.BAD_REQUEST,
    )


async def _async_handle_streamable_message(
    request: web.Request,
    context: Context,
    llm_api_id: str | list[str],
    read_only: bool,
) -> web.StreamResponse:
    """Process a single JSON-RPC message for the given LLM API."""
    # The request must include a JSON-RPC message
    if CONTENT_TYPE_JSON not in request.headers.get("accept", ""):
        raise HTTPBadRequest(text=f"Client must accept {CONTENT_TYPE_JSON}")
    if request.content_type != CONTENT_TYPE_JSON:
        raise HTTPBadRequest(text=f"Content-Type must be {CONTENT_TYPE_JSON}")
    try:
        json_data = await request.json()
    except ValueError as err:
        _LOGGER.debug("Failed to parse message as JSON: %s", err)
        return _jsonrpc_error_response(types.PARSE_ERROR, "Parse error", None)
    try:
        message = JSONRPC_MESSAGE_ADAPTER.validate_python(json_data)
    except ValueError as err:
        _LOGGER.debug("Failed to parse message as JSON-RPC message: %s", err)
        return _jsonrpc_error_response(
            types.INVALID_REQUEST,
            "Request must be a JSON-RPC message",
            _recover_request_id(json_data),
        )

    _LOGGER.debug("Received client message: %s", message)

    # For notifications and responses only, return 202 Accepted
    if not isinstance(message, JSONRPCRequest):
        _LOGGER.debug("Notification or response received, returning 202")
        return web.Response(status=HTTPStatus.ACCEPTED)

    if message.method not in KNOWN_MCP_METHODS:
        error_response = types.JSONRPCError(
            jsonrpc="2.0",
            id=message.id,
            error=types.ErrorData(
                code=types.METHOD_NOT_FOUND,
                message="Method not found",
                data=message.method,
            ),
        )
        return web.json_response(
            data=error_response.model_dump(by_alias=True, exclude_none=True),
        )

    # The MCP server runs as a background task for the duration of the
    # request. We open a buffered stream pair to communicate with it. The
    # request is sent to the MCP server and we wait for a single response
    # then shut down the server.
    server, options = await create_mcp_server(request, context, llm_api_id, read_only)

    protocol_version = (
        request.headers.get(MCP_PROTOCOL_VERSION_HEADER) or DEFAULT_NEGOTIATED_VERSION
    )

    async with create_streams() as streams:
        dispatcher: JSONRPCDispatcher[TransportContext] = JSONRPCDispatcher(
            streams.read_stream,
            streams.write_stream,
            inline_methods=frozenset({"initialize"}),
            transport_builder=lambda _md: TransportContext(
                kind="streamable-http", can_send_request=False
            ),
        )
        connection = Connection.from_envelope(protocol_version, None, None)

        async def run_server() -> None:
            async with server.lifespan(server) as lifespan_state:
                await serve_connection(
                    server,
                    dispatcher,
                    connection=connection,
                    lifespan_state=lifespan_state,
                    init_options=options,
                )

        async with asyncio.timeout(TIMEOUT), anyio.create_task_group() as tg:
            tg.start_soon(run_server)

            await streams.read_stream_writer.send(
                SessionMessage(
                    message,
                    ServerMessageMetadata(
                        request_context=MCPRequestContext(
                            device_id=request.headers.get(HTTP_HEADER_HA_DEVICE_ID)
                        )
                    ),
                )
            )
            session_message = await anext(streams.write_stream_reader)
            tg.cancel_scope.cancel()

        _LOGGER.debug("Sending response: %s", session_message)
        return web.json_response(
            data=session_message.message.model_dump(by_alias=True, exclude_none=True),
        )


class ModelContextProtocolStreamableView(HomeAssistantView):
    """Model Context Protocol Streamable HTTP endpoint.

    This serves the configured LLM APIs and requires admin access when the
    config entry is configured to require it.
    """

    name = f"{DOMAIN}:streamable"
    url = STREAMABLE_API

    async def post(self, request: web.Request) -> web.StreamResponse:
        """Process JSON-RPC messages for the configured LLM APIs."""
        hass = request.app[KEY_HASS]
        entry = async_get_config_entry(hass)
        _validate_admin(request, entry)
        return await _async_handle_streamable_message(
            request,
            self.context(request),
            _entry_llm_api_ids(hass, entry),
            entry.data[CONF_READ_ONLY],
        )


class ModelContextProtocolStreamableApiView(HomeAssistantView):
    """Model Context Protocol Streamable HTTP endpoint for a specific LLM API.

    The LLM API is selected by its ID in the URL. These endpoints require
    admin access, except for the Assist API.
    """

    name = f"{DOMAIN}:streamable_api"
    url = f"{STREAMABLE_API}/{{api_id}}"

    async def post(self, request: web.Request, api_id: str) -> web.StreamResponse:
        """Process JSON-RPC messages for the LLM API identified by api_id."""
        hass = request.app[KEY_HASS]
        if api_id != llm.LLM_API_ASSIST and not request["hass_user"].is_admin:
            raise HTTPForbidden
        if api_id not in {api.id for api in llm.async_get_apis(hass)}:
            raise HTTPNotFound(text=f"Unknown LLM API '{api_id}'")
        return await _async_handle_streamable_message(
            request, self.context(request), api_id, read_only=False
        )
