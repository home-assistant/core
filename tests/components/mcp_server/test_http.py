"""Test the Model Context Protocol Server init module."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, time
from http import HTTPStatus
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp.hdrs import (
    ACCESS_CONTROL_ALLOW_HEADERS,
    ACCESS_CONTROL_ALLOW_ORIGIN,
    ACCESS_CONTROL_REQUEST_HEADERS,
    ACCESS_CONTROL_REQUEST_METHOD,
    ORIGIN,
)
import mcp
import mcp.client.session
import mcp.client.sse
import mcp.client.streamable_http
from mcp.shared.exceptions import MCPError
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, setup_test_component_platform
from pytest_homeassistant.typing import ClientSessionGenerator
from yarl import URL

from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.intent import async_register_timer_handler
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.mcp_server.const import DOMAIN, STATELESS_LLM_API
from homeassistant.components.mcp_server.http import (
    MESSAGES_API,
    SSE_API,
    STREAMABLE_API,
)
from homeassistant.components.media_player import BrowseMedia
from homeassistant.components.media_source import BrowseMediaSource
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_LLM_HASS_API,
    CONTENT_TYPE_JSON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    llm,
)
from homeassistant.helpers.httpx_client import create_async_httpx_client
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType

from .conftest import TEST_LLM_API_ID, MockLLMAPI

from tests.components.light.common import MockLight

_LOGGER = logging.getLogger(__name__)

TEST_ENTITY = "light.kitchen"
DEVICE_ID_META_KEY = "io.home-assistant/device_id"
DEVICE_ID_HEADER = "Home-Assistant-Device-Id"
TRUSTED_ORIGIN = "https://mcp.example.com"
SNAPSHOT_RESOURCE_URI = "homeassistant://assist/context-snapshot"
type MCPClientFactory = Callable[
    [HomeAssistant, str, str],
    AbstractAsyncContextManager[mcp.client.session.ClientSession],
]
type MCPRequestSender = Callable[
    [JsonObjectType, dict[str, str]], Awaitable[JsonObjectType]
]
INITIALIZE_MESSAGE = {
    "jsonrpc": "2.0",
    "id": "request-id-1",
    "method": "initialize",
    "params": {
        "protocolVersion": "1.0",
        "capabilities": {},
        "clientInfo": {
            "name": "test",
            "version": "1",
        },
    },
}
EVENT_PREFIX = "event: "
DATA_PREFIX = "data: "
EXPECTED_PROMPT_ENTITY_DEFINITION = """
- names: Kitchen Light
  domain: light
  areas: Kitchen
"""


class _StubTool(llm.Tool):
    """Minimal tool with a configurable parameter schema."""

    name = "test_tool"
    integration = "test"

    def __init__(self, parameters: probatio.Schema) -> None:
        """Initialize the stub tool."""
        self.parameters = parameters

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> JsonObjectType:
        """Return an empty result."""
        return {}


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_config: ConfigType
) -> None:
    """Set up the config entry."""
    assert await async_setup_component(hass, "http", hass_config)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.fixture(autouse=True)
async def mock_entities(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    setup_integration: None,
) -> None:
    """Fixture to expose entities to the conversation agent."""
    entity = MockLight("Kitchen Light", STATE_OFF)
    entity.entity_id = TEST_ENTITY
    entity.unique_id = "test-light-unique-id"
    setup_test_component_platform(hass, LIGHT_DOMAIN, [entity])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {LIGHT_DOMAIN: [{"platform": "test"}]},
    )
    await hass.async_block_till_done()
    kitchen = area_registry.async_get_or_create("Kitchen")
    entity_registry.async_update_entity(TEST_ENTITY, area_id=kitchen.id)

    async_expose_entity(hass, CONVERSATION_DOMAIN, TEST_ENTITY, True)


async def sse_response_reader(
    response: aiohttp.ClientResponse,
) -> AsyncGenerator[tuple[str, str]]:
    """Read SSE responses from the server and emit event messages.

    SSE responses are formatted as:
        event: event-name
        data: event-data
    and this function emits each event-name and event-data as a tuple.
    """
    it = aiter(response.content)
    while True:
        line = (await anext(it)).decode()
        if not line.startswith(EVENT_PREFIX):
            raise ValueError("Expected event")
        event = line[len(EVENT_PREFIX) :].strip()
        line = (await anext(it)).decode()
        if not line.startswith(DATA_PREFIX):
            raise ValueError("Expected data")
        data = line[len(DATA_PREFIX) :].strip()
        line = (await anext(it)).decode()
        assert line == "\r\n"
        yield event, data


@pytest.mark.parametrize(
    "hass_config", [{"http": {"cors_allowed_origins": [TRUSTED_ORIGIN]}}]
)
@pytest.mark.parametrize(
    ("url", "method"),
    [
        pytest.param(STREAMABLE_API, "POST", id="streamable"),
        pytest.param(
            f"{STREAMABLE_API}/{llm.LLM_API_ASSIST}", "POST", id="streamable-api"
        ),
        pytest.param(SSE_API, "GET", id="sse"),
        pytest.param(
            MESSAGES_API.format(session_id="test-session"), "POST", id="sse-messages"
        ),
    ],
)
@pytest.mark.parametrize(
    ("origin", "expected_status", "expected_origin", "device_header_allowed"),
    [
        pytest.param(TRUSTED_ORIGIN, HTTPStatus.OK, TRUSTED_ORIGIN, True, id="allowed"),
        pytest.param(
            "https://untrusted.example.com",
            HTTPStatus.FORBIDDEN,
            None,
            False,
            id="untrusted",
        ),
    ],
)
async def test_device_id_header_preflight(
    hass_client_no_auth: ClientSessionGenerator,
    url: str,
    method: str,
    origin: str,
    expected_status: HTTPStatus,
    expected_origin: str | None,
    device_header_allowed: bool,
) -> None:
    """Allow the device header only for configured origins."""
    client = await hass_client_no_auth()

    response = await client.options(
        url,
        headers={
            ORIGIN: origin,
            ACCESS_CONTROL_REQUEST_METHOD: method,
            ACCESS_CONTROL_REQUEST_HEADERS: (
                "authorization,content-type,home-assistant-device-id"
            ),
        },
    )

    assert response.status == expected_status
    assert response.headers.get(ACCESS_CONTROL_ALLOW_ORIGIN) == expected_origin
    allowed_headers = {
        header.strip().lower()
        for header in response.headers.get(ACCESS_CONTROL_ALLOW_HEADERS, "").split(",")
    }
    assert ("home-assistant-device-id" in allowed_headers) is device_header_allowed


async def test_http_sse(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test SSE endpoint can be used to receive MCP messages."""

    client = await hass_client()

    # Start an SSE session
    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.OK

    # Decode a single SSE response that sends the messages endpoint
    reader = sse_response_reader(response)
    event, endpoint_url = await anext(reader)
    assert event == "endpoint"

    # Send an initialize message on the messages endpoint
    response = await client.post(endpoint_url, json=INITIALIZE_MESSAGE)
    assert response.status == HTTPStatus.OK

    # Decode the initialize response event message from the SSE stream
    event, data = await anext(reader)
    assert event == "message"
    message = json.loads(data)
    assert message.get("jsonrpc") == "2.0"
    assert message.get("id") == "request-id-1"
    assert "serverInfo" in message.get("result", {})
    assert "protocolVersion" in message.get("result", {})


async def test_http_messages_missing_session_id(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the tools list endpoint."""

    client = await hass_client()
    response = await client.post(MESSAGES_API.format(session_id="invalid-session-id"))
    assert response.status == HTTPStatus.NOT_FOUND
    response_data = await response.text()
    assert response_data == "Could not find session ID 'invalid-session-id'"


async def test_http_messages_invalid_message_format(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the tools list endpoint."""

    client = await hass_client()
    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.OK
    reader = sse_response_reader(response)
    event, endpoint_url = await anext(reader)
    assert event == "endpoint"

    response = await client.post(endpoint_url, json={"invalid": "message"})
    assert response.status == HTTPStatus.BAD_REQUEST
    response_data = await response.text()
    assert response_data == "Could not parse message"


async def test_http_sse_multiple_config_entries(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the SSE endpoint will fail with multiple config entries.

    This cannot happen in practice as the integration only supports a single
    config entry, but this is added for test coverage.
    """

    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_LLM_HASS_API: ["llm-api-id"]}
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)

    client = await hass_client()

    # Attempt to start an SSE session will fail
    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.NOT_FOUND
    response_data = await response.text()
    assert "Found multiple Model Context Protocol" in response_data


async def test_http_sse_no_config_entry(
    hass: HomeAssistant,
    setup_integration: None,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the SSE endpoint fails with a missing config entry."""

    await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    client = await hass_client()

    # Start an SSE session
    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.NOT_FOUND
    response_data = await response.text()
    assert "Model Context Protocol server is not configured" in response_data


async def test_http_messages_no_config_entry(
    hass: HomeAssistant,
    setup_integration: None,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the message endpoint will fail if the config entry is unloaded."""

    client = await hass_client()

    # Start an SSE session
    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.OK
    reader = sse_response_reader(response)
    event, endpoint_url = await anext(reader)
    assert event == "endpoint"

    # Invalidate the session by unloading the config entry
    await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    # Reload the config entry and ensure the session is not found
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED

    response = await client.post(endpoint_url, json=INITIALIZE_MESSAGE)
    assert response.status == HTTPStatus.NOT_FOUND
    response_data = await response.text()
    assert "Could not find session ID" in response_data


async def test_options_flow_closes_sessions(
    hass: HomeAssistant,
    setup_integration: None,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test an open SSE session is closed when the selected APIs change."""
    llm.async_register_api(
        hass, MockLLMAPI(hass=hass, id=TEST_LLM_API_ID, name="Test API")
    )
    client = await hass_client()

    # Start an SSE session
    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.OK
    reader = sse_response_reader(response)
    event, endpoint_url = await anext(reader)
    assert event == "endpoint"

    # Change the exposed LLM APIs
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_LLM_HASS_API: [TEST_LLM_API_ID]},
    )
    await hass.async_block_till_done()

    # The session serving the previous APIs is gone
    response = await client.post(endpoint_url, json=INITIALIZE_MESSAGE)
    assert response.status == HTTPStatus.NOT_FOUND
    response_data = await response.text()
    assert "Could not find session ID" in response_data


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("method", "path"),
    [
        pytest.param("GET", SSE_API, id="sse"),
        pytest.param(
            "POST", MESSAGES_API.format(session_id="session-id"), id="messages"
        ),
        pytest.param("POST", STREAMABLE_API, id="streamable"),
        pytest.param(
            "POST", f"{STREAMABLE_API}/{TEST_LLM_API_ID}", id="streamable-api"
        ),
    ],
)
async def test_http_requires_authentication(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    method: str,
    path: str,
) -> None:
    """Test every MCP endpoint requires authentication and advertises RFC9728 metadata."""
    assert await async_setup_component(hass, "auth", {})
    client = await hass_client_no_auth()
    base_url = f"http://{client.host}:{client.port}"
    hass.config.internal_url = base_url

    response = await client.request(method, path)
    assert response.status == HTTPStatus.UNAUTHORIZED
    expected_metadata_url = f"{base_url}/.well-known/oauth-protected-resource{path}"
    assert (
        response.headers["WWW-Authenticate"]
        == f'Bearer resource_metadata="{expected_metadata_url}"'
    )

    metadata_response = await client.get(f"/.well-known/oauth-protected-resource{path}")
    assert metadata_response.status == HTTPStatus.OK
    assert await metadata_response.json() == {
        "resource": str(client.make_url(path)),
        "authorization_servers": [base_url],
        "resource_documentation": "https://contributors.home-assistant.io/core/internals/auth-api/",
    }


@pytest.fixture(params=["sse", "streamable"])
def mcp_protocol(request: pytest.FixtureRequest):
    """Fixture to parametrize tests with different MCP protocols."""
    return request.param


@pytest.fixture
async def mcp_url(mcp_protocol: str, hass_client: ClientSessionGenerator) -> str:
    """Fixture to get the MCP integration URL."""
    if mcp_protocol == "sse":
        url = SSE_API
    else:
        url = STREAMABLE_API
    client = await hass_client()
    return str(client.make_url(url))


@asynccontextmanager
async def mcp_sse_session(
    hass: HomeAssistant,
    mcp_url: str,
    hass_supervisor_access_token: str,
) -> AsyncGenerator[mcp.client.session.ClientSession]:
    """Create an MCP session."""

    headers = {"Authorization": f"Bearer {hass_supervisor_access_token}"}

    # pylint: disable-next=contextmanager-generator-missing-cleanup
    async with (
        mcp.client.sse.sse_client(mcp_url, headers=headers) as streams,
        mcp.client.session.ClientSession(*streams) as session,
    ):
        await session.initialize()
        yield session


@asynccontextmanager
async def mcp_streamable_session(
    hass: HomeAssistant,
    mcp_url: str,
    hass_supervisor_access_token: str,
) -> AsyncGenerator[mcp.client.session.ClientSession]:
    """Create an MCP session."""

    headers = {"Authorization": f"Bearer {hass_supervisor_access_token}"}

    async with (
        mcp.client.streamable_http.streamable_http_client(
            mcp_url, http_client=create_async_httpx_client(hass, headers=headers)
        ) as (read_stream, write_stream),
        mcp.client.session.ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        yield session


@pytest.fixture(name="mcp_client")
def mcp_client_fixture(mcp_protocol: str) -> Any:
    """Fixture to parametrize tests with different MCP clients."""
    if mcp_protocol == "sse":
        return mcp_sse_session
    if mcp_protocol == "streamable":
        return mcp_streamable_session
    raise ValueError(f"Unknown MCP protocol: {mcp_protocol}")


async def test_server_icons(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mcp_protocol: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Advertise a frontend icon that can be fetched without authentication."""
    assert await async_setup_component(hass, "frontend", {})
    client = await hass_client()
    mcp_url = str(
        client.make_url({"sse": SSE_API, "streamable": STREAMABLE_API}[mcp_protocol])
    )
    base_url = str(URL(mcp_url).origin())
    # The icon URL follows the origin of the request, not the configured URLs
    hass.config.internal_url = "http://homeassistant.local:8123"
    hass.config.external_url = "https://example.com"

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        assert session.server_info is not None
        assert session.server_info.icons == [
            mcp.types.Icon(
                src=f"{base_url}/static/icons/favicon-192x192.png",
                mime_type="image/png",
                sizes=["192x192"],
            )
        ]

        async with (
            aiohttp.ClientSession() as icon_client,
            icon_client.get(
                session.server_info.icons[0].src, allow_redirects=False
            ) as response,
        ):
            assert response.status == HTTPStatus.OK
            assert response.content_type == "image/png"
            assert (await response.read()).startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize(
    ("body", "expected_error"),
    [
        pytest.param(
            "not json",
            {"id": None, "error": {"code": -32700, "message": "Parse error"}},
            id="not_json",
        ),
        pytest.param(
            '{"jsonrpc": "2.0", "id": 5, "method": 1}',
            {
                "id": 5,
                "error": {
                    "code": -32600,
                    "message": "Request must be a JSON-RPC message",
                },
            },
            id="invalid_request_with_id",
        ),
        pytest.param(
            '{"invalid": "message"}',
            {
                "id": None,
                "error": {
                    "code": -32600,
                    "message": "Request must be a JSON-RPC message",
                },
            },
            id="not_a_message",
        ),
        pytest.param(
            '{"jsonrpc": "2.0", "id": true, "method": 1}',
            {
                "id": None,
                "error": {
                    "code": -32600,
                    "message": "Request must be a JSON-RPC message",
                },
            },
            id="invalid_request_with_invalid_id",
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_streamable_invalid_body(
    hass_client: ClientSessionGenerator,
    body: str,
    expected_error: JsonObjectType,
) -> None:
    """Test a JSON-RPC error answers a body that is not a JSON-RPC message."""
    client = await hass_client()

    response = await client.post(
        STREAMABLE_API,
        data=body,
        headers={"Accept": CONTENT_TYPE_JSON, "Content-Type": CONTENT_TYPE_JSON},
    )

    assert response.status == HTTPStatus.BAD_REQUEST
    assert await response.json() == {"jsonrpc": "2.0", **expected_error}


@pytest.fixture
async def mcp_request_sender(
    mcp_protocol: str,
    hass_client: ClientSessionGenerator,
) -> AsyncGenerator[MCPRequestSender]:
    """Send raw requests, preserving metadata values and per-request headers."""
    client = await hass_client()
    endpoint_url = STREAMABLE_API
    sse_response = None
    reader = None
    if mcp_protocol == "sse":
        sse_response = await client.get(
            SSE_API, headers={DEVICE_ID_HEADER: "connection-device"}
        )
        assert sse_response.status == HTTPStatus.OK
        reader = sse_response_reader(sse_response)
        event, endpoint_url = await anext(reader)
        assert event == "endpoint"

    async def send_request(
        message: JsonObjectType, headers: dict[str, str]
    ) -> JsonObjectType:
        response = await client.post(
            endpoint_url,
            json={"jsonrpc": "2.0", "id": "request-id", **message},
            headers={"Accept": CONTENT_TYPE_JSON, **headers},
        )
        assert response.status == HTTPStatus.OK
        if reader is None:
            return await response.json()
        event, data = await anext(reader)
        assert event == "message"
        return json.loads(data)

    await send_request(INITIALIZE_MESSAGE, {DEVICE_ID_HEADER: "initialize-device"})
    if reader is not None:
        response = await client.post(
            endpoint_url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert response.status == HTTPStatus.OK

    try:
        yield send_request
    finally:
        if sse_response is not None:
            sse_response.close()


@pytest.mark.parametrize(
    ("metadata", "headers"),
    [
        pytest.param({DEVICE_ID_META_KEY: "test-device"}, {}, id="metadata"),
        pytest.param({}, {DEVICE_ID_HEADER: "test-device"}, id="header"),
    ],
)
@pytest.mark.parametrize(
    ("mcp_request", "result_type"),
    [
        pytest.param(
            mcp.types.ListToolsRequest(),
            mcp.types.ListToolsResult,
            id="tools-list",
        ),
        pytest.param(
            mcp.types.CallToolRequest(
                params=mcp.types.CallToolRequestParams(
                    name="intent__HassTurnOn",
                    arguments={"name": "kitchen light"},
                )
            ),
            mcp.types.CallToolResult,
            id="tools-call",
        ),
        pytest.param(
            mcp.types.ListPromptsRequest(),
            mcp.types.ListPromptsResult,
            id="prompts-list",
        ),
        pytest.param(
            mcp.types.GetPromptRequest(
                params=mcp.types.GetPromptRequestParams(name="Device control")
            ),
            mcp.types.GetPromptResult,
            id="prompts-get",
        ),
        pytest.param(
            mcp.types.ListResourcesRequest(),
            mcp.types.ListResourcesResult,
            id="resources-list",
        ),
        pytest.param(
            mcp.types.ReadResourceRequest(
                params=mcp.types.ReadResourceRequestParams(uri=SNAPSHOT_RESOURCE_URI)
            ),
            mcp.types.ReadResourceResult,
            id="resources-read",
        ),
    ],
)
async def test_request_device_id(
    mcp_request_sender: MCPRequestSender,
    mcp_request: mcp.types.ClientRequest,
    result_type: type[mcp.types.Result],
    metadata: dict[str, str],
    headers: dict[str, str],
) -> None:
    """Apply the caller device to each request without retaining it in the session."""
    request_data = mcp_request.model_dump(mode="json", by_alias=True, exclude_none=True)
    request_data.setdefault("params", {})["_meta"] = metadata

    with patch(
        "homeassistant.helpers.llm.async_get_api", wraps=llm.async_get_api
    ) as mock_get_api:
        response = await mcp_request_sender(request_data, headers)
        result_type.model_validate(response["result"])
        assert mock_get_api.await_count > 0
        device_contexts = [call.args[2] for call in mock_get_api.await_args_list]
        assert {context.device_id for context in device_contexts} == {"test-device"}
        mock_get_api.reset_mock()

        request_data = mcp_request.model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
        response = await mcp_request_sender(
            request_data, {DEVICE_ID_HEADER: "other-device"}
        )
        result_type.model_validate(response["result"])
        assert mock_get_api.await_count > 0
        changed_contexts = [call.args[2] for call in mock_get_api.await_args_list]
        assert {context.device_id for context in changed_contexts} == {"other-device"}
        mock_get_api.reset_mock()

        response = await mcp_request_sender(request_data, {})
        result_type.model_validate(response["result"])

    assert mock_get_api.await_count > 0
    contexts = [call.args[2] for call in mock_get_api.await_args_list]
    assert {context.device_id for context in contexts} == {None}
    assert {context.device_id for context in device_contexts} == {"test-device"}
    assert {context.device_id for context in changed_contexts} == {"other-device"}


@pytest.mark.parametrize(
    ("metadata", "headers", "expected_device_id"),
    [
        pytest.param(
            {DEVICE_ID_META_KEY: "metadata-device"},
            {DEVICE_ID_HEADER: "header-device"},
            "metadata-device",
            id="metadata-precedence",
        ),
        pytest.param(
            {DEVICE_ID_META_KEY: None},
            {DEVICE_ID_HEADER: "header-device"},
            None,
            id="null-metadata-precedence",
        ),
        pytest.param(
            {DEVICE_ID_META_KEY: ""},
            {DEVICE_ID_HEADER: "header-device"},
            "",
            id="empty-metadata-precedence",
        ),
        pytest.param(
            {"other": "value"},
            {DEVICE_ID_HEADER: "header-device"},
            "header-device",
            id="unrelated-metadata-fallback",
        ),
        pytest.param(
            {},
            {"home-assistant-device-id": "header-device"},
            "header-device",
            id="lowercase-header",
        ),
    ],
)
async def test_request_device_id_header_precedence(
    mcp_request_sender: MCPRequestSender,
    metadata: dict[str, str | None],
    headers: dict[str, str],
    expected_device_id: str | None,
) -> None:
    """Use the header only when caller device metadata is absent."""
    with patch(
        "homeassistant.helpers.llm.async_get_api", wraps=llm.async_get_api
    ) as mock_get_api:
        response = await mcp_request_sender(
            {"method": "tools/list", "params": {"_meta": metadata}}, headers
        )

    mcp.types.ListToolsResult.model_validate(response["result"])
    mock_get_api.assert_awaited_once()
    assert mock_get_api.await_args.args[2].device_id == expected_device_id


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param({}, id="empty"),
        pytest.param({"other": "value"}, id="unrelated"),
        pytest.param({DEVICE_ID_META_KEY: None}, id="null-device"),
    ],
)
async def test_request_metadata_without_device_id(
    mcp_request_sender: MCPRequestSender,
    metadata: dict[str, str | None],
) -> None:
    """Requests do not inherit device headers from the connection or initialize."""
    with patch(
        "homeassistant.helpers.llm.async_get_api", wraps=llm.async_get_api
    ) as mock_get_api:
        response = await mcp_request_sender(
            {"method": "tools/list", "params": {"_meta": metadata}}, {}
        )

    mcp.types.ListToolsResult.model_validate(response["result"])
    mock_get_api.assert_awaited_once()
    assert mock_get_api.await_args.args[2].device_id is None


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-header"),
        pytest.param({DEVICE_ID_HEADER: "header-device"}, id="valid-header"),
    ],
)
@pytest.mark.parametrize(
    "device_id",
    [
        pytest.param(123, id="number"),
        pytest.param(True, id="boolean"),
        pytest.param(["test-device"], id="list"),
        pytest.param({"id": "test-device"}, id="object"),
    ],
)
async def test_request_invalid_device_id(
    mcp_request_sender: MCPRequestSender,
    device_id: int | bool | list[str] | dict[str, str],
    headers: dict[str, str],
) -> None:
    """Reject invalid caller device metadata even when a valid header is supplied."""
    response = await mcp_request_sender(
        {"method": "tools/list", "params": {"_meta": {DEVICE_ID_META_KEY: device_id}}},
        headers,
    )

    assert (
        mcp.types.JSONRPCError.model_validate(response).error.message
        == "io.home-assistant/device_id must be a string"
    )


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-header"),
        pytest.param({DEVICE_ID_HEADER: "header-device"}, id="valid-header"),
    ],
)
async def test_tool_call_invalid_device_id(
    hass: HomeAssistant,
    mcp_request_sender: MCPRequestSender,
    headers: dict[str, str],
) -> None:
    """Invalid caller metadata returns an error without performing the action."""
    response = await mcp_request_sender(
        {
            "method": "tools/call",
            "params": {
                "name": "intent__HassTurnOn",
                "arguments": {"name": "kitchen light"},
                "_meta": {DEVICE_ID_META_KEY: 123},
            },
        },
        headers,
    )

    assert (
        mcp.types.JSONRPCError.model_validate(response).error.message
        == "io.home-assistant/device_id must be a string"
    )
    assert hass.states.get(TEST_ENTITY).state == STATE_OFF


async def test_request_device_id_enables_timer_tools(
    hass: HomeAssistant,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Offer timer tools only for requests from a device that supports timers."""

    def handle_timer(*args: object) -> None:
        pass

    async_register_timer_handler(hass, "test-device", handle_timer)

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools(
            params=mcp.types.PaginatedRequestParams(
                _meta={DEVICE_ID_META_KEY: "test-device"}
            )
        )
        assert "intent__HassStartTimer" in {tool.name for tool in result.tools}

        result = await session.list_tools()
        assert "intent__HassStartTimer" not in {tool.name for tool in result.tools}


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_mcp_tools_list(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the tools list endpoint."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()

    # Pick a single arbitrary tool and test that description and parameters
    # are converted correctly.
    tool = next(
        iter(tool for tool in result.tools if tool.name == "intent__HassTurnOn")
    )
    assert tool.name == "intent__HassTurnOn"
    assert tool.description is not None
    assert tool.input_schema
    assert tool.input_schema.get("type") == "object"
    properties = tool.input_schema.get("properties")
    assert properties.get("name") == {"type": "string"}
    assert tool.annotations == mcp.types.ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    )


@pytest.mark.parametrize("llm_hass_api", [TEST_LLM_API_ID])
@pytest.mark.parametrize(
    ("parameters", "expected_required"),
    [
        pytest.param(
            probatio.Schema(
                {probatio.Required("name"): str, probatio.Optional("area"): str}
            ),
            ["name"],
            id="required-and-optional",
        ),
        pytest.param(
            probatio.Schema({probatio.Optional("area"): str}),
            None,
            id="optional-only",
        ),
    ],
)
async def test_mcp_tools_list_required_parameters(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
    parameters: probatio.Schema,
    expected_required: list[str] | None,
) -> None:
    """Test the tools list advertises the required tool parameters."""

    llm.async_register_api(
        hass,
        MockLLMAPI(
            hass=hass,
            id=TEST_LLM_API_ID,
            name="Test API",
            tools=[_StubTool(parameters)],
        ),
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()

    tool = next(iter(tool for tool in result.tools if tool.name == "test_tool"))
    assert tool.input_schema.get("type") == "object"
    assert tool.input_schema.get("required") == expected_required


@pytest.mark.parametrize("llm_hass_api", [TEST_LLM_API_ID])
async def test_mcp_tools_list_schema_without_properties(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Test a tool whose schema has no properties does not break tools/list."""

    llm.async_register_api(
        hass,
        MockLLMAPI(
            hass=hass,
            id=TEST_LLM_API_ID,
            name="Test API",
            tools=[_StubTool(probatio.from_openapi({"type": "object"}))],
        ),
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()

    tool = next(iter(tool for tool in result.tools if tool.name == "test_tool"))
    assert tool.input_schema == {"type": "object", "properties": {}}


@pytest.mark.parametrize(("all_llm_apis", "llm_hass_api"), [(True, [])])
async def test_mcp_tools_list_all_llm_apis(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Test all LLM APIs are exposed, including LLM APIs registered after setup."""
    llm.async_register_api(
        hass,
        MockLLMAPI(
            hass=hass,
            id=TEST_LLM_API_ID,
            name="Test API",
            tools=[_StubTool(probatio.Schema({}))],
        ),
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()

    tool_names = {tool.name for tool in result.tools}
    assert "homeassistant__GetLiveContext" in tool_names
    assert "assist__homeassistant__GetLiveContext" not in tool_names
    assert "device-control__homeassistant__GetLiveContext" not in tool_names
    assert "test_tool" in tool_names
    assert [tool.name for tool in result.tools].count("llm__GetDateTime") == 1


@pytest.mark.parametrize("llm_hass_api", [[llm.LLM_API_ASSIST, TEST_LLM_API_ID]])
async def test_mcp_merged_live_context(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Call live context with its unchanged name in a merged API."""
    llm.async_register_api(
        hass, MockLLMAPI(hass=hass, id=TEST_LLM_API_ID, name="Test API")
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.call_tool(
            name="homeassistant__GetLiveContext", arguments={"domain": "light"}
        )

    assert not result.is_error
    assert "Kitchen Light" in result.content[0].text


@pytest.mark.parametrize("llm_hass_api", [[llm.LLM_API_ASSIST, TEST_LLM_API_ID]])
@pytest.mark.parametrize("read_only", [True])
async def test_mcp_merged_read_only_blocks_write_tools(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Merged write tools are excluded by the read-only tool filter."""
    llm.async_register_api(
        hass, MockLLMAPI(hass=hass, id=TEST_LLM_API_ID, name="Test API")
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.call_tool(
            name="intent__HassTurnOn",
            arguments={"name": "kitchen light"},
        )

    assert result.is_error
    assert 'Tool "intent__HassTurnOn" not found' in result.content[0].text
    assert hass.states.get(TEST_ENTITY).state == STATE_OFF


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("llm_hass_api", [TEST_LLM_API_ID])
@pytest.mark.parametrize(
    ("parameters", "expected_schema"),
    [
        pytest.param(
            probatio.Schema(
                {probatio.Optional("value"): probatio.Range(min=0, min_included=False)}
            ),
            {"type": "number", "exclusiveMinimum": 0},
            id="exclusive-minimum",
        ),
        pytest.param(
            probatio.Schema({probatio.Optional("value"): probatio.Maybe(str)}),
            {"anyOf": [{"type": "null"}, {"type": "string"}]},
            id="nullable",
        ),
    ],
)
async def test_mcp_tools_list_json_schema(
    hass: HomeAssistant,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
    parameters: probatio.Schema,
    expected_schema: JsonObjectType,
) -> None:
    """Test tool parameters use JSON Schema 2020-12 compatible representations."""
    llm.async_register_api(
        hass,
        MockLLMAPI(
            hass=hass,
            id=TEST_LLM_API_ID,
            name="Test API",
            tools=[_StubTool(parameters)],
        ),
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()

    tool = next(tool for tool in result.tools if tool.name == "test_tool")
    assert tool.input_schema["properties"]["value"] == expected_schema


@pytest.mark.parametrize("llm_hass_api", [TEST_LLM_API_ID])
async def test_mcp_tools_list_metadata(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Test the tools list advertises the tool title and annotations."""

    class _AnnotatedTool(_StubTool):
        """Tool that declares it only reads."""

        title = "Test tool"
        annotations = llm.ToolAnnotations(
            read_only=True, destructive=False, idempotent=True, open_world=False
        )

    llm.async_register_api(
        hass,
        MockLLMAPI(
            hass=hass,
            id=TEST_LLM_API_ID,
            name="Test API",
            tools=[_AnnotatedTool(probatio.Schema({}))],
        ),
    )

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()

    tool = next(iter(tool for tool in result.tools if tool.name == "test_tool"))
    assert tool.title == "Test tool"
    assert tool.annotations == mcp.types.ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_mcp_tool_call(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the tool call endpoint."""

    state = hass.states.get("light.kitchen")
    assert state
    assert state.state == STATE_OFF

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.call_tool(
            name="intent__HassTurnOn",
            arguments={"name": "kitchen light"},
        )

    assert not result.is_error
    assert len(result.content) == 1
    assert result.content[0].type == "text"
    # The content is the raw tool call payload
    content = json.loads(result.content[0].text)
    assert content.get("data", {}).get("success")
    assert not content.get("data", {}).get("failed")

    # Verify tool call invocation
    state = hass.states.get("light.kitchen")
    assert state
    assert state.state == STATE_ON


@pytest.mark.parametrize("read_only", [True])
async def test_mcp_read_only(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: MCPClientFactory,
    hass_supervisor_access_token: str,
) -> None:
    """Test the read-only option only exposes tools that do not change anything."""
    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_tools()
        tool_names = {tool.name for tool in result.tools}
        assert "homeassistant__GetLiveContext" in tool_names
        assert "intent__HassTurnOn" not in tool_names
        assert all(tool.annotations.read_only_hint for tool in result.tools)

        result = await session.call_tool(
            name="intent__HassTurnOn",
            arguments={"name": "kitchen light"},
        )

    assert result.is_error
    assert "not found" in result.content[0].text
    state = hass.states.get(TEST_ENTITY)
    assert state
    assert state.state == STATE_OFF


async def test_mcp_tool_call_failed(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the tool call endpoint with a failure."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.call_tool(
            name="intent__HassTurnOn",
            arguments={"name": "backyard"},
        )

    assert result.is_error
    assert len(result.content) == 1
    assert result.content[0].type == "text"
    assert "Error calling tool" in result.content[0].text


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_prompt_list(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the list prompt endpoint."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_prompts()

    assert len(result.prompts) == 1
    prompt = result.prompts[0]
    assert prompt.name == "Device control"
    assert prompt.description == "Default prompt for Home Assistant Device control API"


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_prompt_get(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the get prompt endpoint."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.get_prompt(name="Device control")

    assert result.description == "Default prompt for Home Assistant Device control API"
    assert len(result.messages) == 1
    assert result.messages[0].role == "assistant"
    assert result.messages[0].content.type == "text"
    assert "When controlling Home Assistant" in result.messages[0].content.text
    assert EXPECTED_PROMPT_ENTITY_DEFINITION in result.messages[0].content.text


async def test_get_unknown_prompt(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the get prompt endpoint."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        with pytest.raises(MCPError):
            await session.get_prompt(name="Unknown")


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_mcp_resources_list(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the resource list endpoint."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_resources()

    assert len(result.resources) == 1
    resource = result.resources[0]
    assert str(resource.uri) == SNAPSHOT_RESOURCE_URI
    assert resource.name == "assist_context_snapshot"
    assert resource.title == "Assist context snapshot"
    assert resource.description is not None
    assert resource.mime_type == "text/plain"


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_mcp_resource_templates_list(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the resource templates list endpoint returns an empty list."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_resource_templates()

    assert result.resource_templates == []


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_mcp_resource_read(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test reading an MCP resource."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        resources = await session.list_resources()
        resource = resources.resources[0]
        result = await session.read_resource(resource.uri)

    assert len(result.contents) == 1
    content = result.contents[0]
    assert content.uri == resource.uri
    assert content.mime_type == "text/plain"
    assert content.text == (
        "Live Context: An overview of the areas and the devices in this smart home:\n"
        "- names: Kitchen Light\n"
        "  domain: light\n"
        "  state: 'off'\n"
        "  areas: Kitchen\n"
    )


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST])
async def test_mcp_resource_read_tool_error(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the client gets the error message when the snapshot cannot be read."""

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        with (
            patch(
                "homeassistant.helpers.llm.APIInstance.async_call_tool",
                return_value=llm.ToolResult(data={}, error=True),
            ),
            pytest.raises(MCPError) as err,
        ):
            await session.read_resource(SNAPSHOT_RESOURCE_URI)

    assert err.value.error.code == mcp.types.INTERNAL_ERROR
    assert (
        err.value.error.message
        == "An error occurred while reading the Assist context snapshot"
    )


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST, STATELESS_LLM_API])
async def test_mcp_resource_read_unknown_resource(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test reading an unknown MCP resource."""

    unknown_uri = mcp.types.Resource(
        uri="homeassistant://assist/missing",
        name="missing",
    ).uri

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        with pytest.raises(MCPError, match="Unknown resource"):
            await session.read_resource(unknown_uri)


@pytest.mark.parametrize("llm_hass_api", [TEST_LLM_API_ID])
async def test_mcp_resources_unavailable_without_live_context_tool(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test resources are unavailable when the selected API exposes no live context."""

    llm.async_register_api(
        hass, MockLLMAPI(hass=hass, id=TEST_LLM_API_ID, name="Test API")
    )

    resource_uri = mcp.types.Resource(
        uri=SNAPSHOT_RESOURCE_URI,
        name="assist_context_snapshot",
    ).uri

    async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
        result = await session.list_resources()

        assert result.resources == []

        with pytest.raises(MCPError, match="Unknown resource"):
            await session.read_resource(resource_uri)


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST])
async def test_mcp_tool_call_unicode(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
) -> None:
    """Test the tool call endpoint preserves unicode characters."""

    # Mock the API instance
    mock_api = AsyncMock()
    mock_api.api.name = "Assist"
    mock_api.tools = []
    mock_api.custom_serializer = None
    mock_api.async_call_tool.return_value = llm.ToolResult(
        data={"message": "这是一个测试"}
    )

    # We need to ensure when the server calls llm.async_get_api, it gets our mock
    # async_get_api is awaited, so we need an AsyncMock
    with patch(
        "homeassistant.helpers.llm.async_get_api", new_callable=AsyncMock
    ) as mock_get_api:
        mock_get_api.return_value = mock_api
        async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
            result = await session.call_tool(
                name="AnyTool",
                arguments={},
            )

    assert not result.is_error
    assert len(result.content) == 1
    assert result.content[0].type == "text"

    # Check that the text contains the raw unicode characters, NOT the escaped version
    response_text = result.content[0].text
    assert "这是一个测试" in response_text
    assert "\\u" not in response_text


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST])
@pytest.mark.parametrize(
    ("tool_result", "expected_is_error"),
    [
        pytest.param(llm.ToolResult(data={"ok": True}), False, id="success"),
        pytest.param(
            llm.ToolResult(data={"error": "nope"}, error=True), True, id="error"
        ),
    ],
)
async def test_mcp_tool_call_error_flag(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
    tool_result: llm.ToolResult,
    expected_is_error: bool,
) -> None:
    """Test a failed tool result is reported to the client as an error."""
    mock_api = AsyncMock()
    mock_api.api.name = "Assist"
    mock_api.tools = []
    mock_api.custom_serializer = None
    mock_api.async_call_tool.return_value = tool_result

    with patch(
        "homeassistant.helpers.llm.async_get_api", new_callable=AsyncMock
    ) as mock_get_api:
        mock_get_api.return_value = mock_api
        async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
            result = await session.call_tool(name="AnyTool", arguments={})

    assert result.is_error == expected_is_error
    assert json.loads(result.content[0].text) == tool_result.data


@pytest.mark.parametrize("llm_hass_api", [llm.LLM_API_ASSIST])
@pytest.mark.parametrize(
    ("media", "content_id", "children"),
    [
        pytest.param(
            BrowseMedia(
                media_class="music",
                media_content_id="track",
                media_content_type="music",
                title="Track",
                can_play=True,
                can_expand=False,
            ),
            "track",
            [],
            id="browse-media",
        ),
        pytest.param(
            BrowseMediaSource(
                domain="dlna_dms",
                identifier="album",
                media_class="directory",
                media_content_type="music",
                title="Album",
                can_play=False,
                can_expand=True,
                children=[
                    BrowseMedia(
                        media_class="music",
                        media_content_id="track",
                        media_content_type="music",
                        title="Track",
                        can_play=True,
                        can_expand=False,
                    )
                ],
            ),
            "media-source://dlna_dms/album",
            ["track"],
            id="browse-media-source",
        ),
    ],
)
async def test_mcp_tool_call_serializes_action_response(
    hass: HomeAssistant,
    setup_integration: None,
    mcp_url: str,
    mcp_client: Any,
    hass_supervisor_access_token: str,
    media: BrowseMedia,
    content_id: str,
    children: list[str],
) -> None:
    """Test media browse objects and time values in tool responses."""
    mock_api = AsyncMock()
    mock_api.api.name = "Assist"
    mock_api.tools = []
    mock_api.custom_serializer = None
    mock_api.async_call_tool.return_value = llm.ToolResult(
        data={
            "response": media,
            "timestamp": datetime(2026, 12, 5, 12, 30, tzinfo=UTC),
            "time": time(12, 30),
        }
    )

    with patch(
        "homeassistant.helpers.llm.async_get_api", new_callable=AsyncMock
    ) as mock_get_api:
        mock_get_api.return_value = mock_api
        async with mcp_client(hass, mcp_url, hass_supervisor_access_token) as session:
            result = await session.call_tool(name="AnyTool", arguments={})

    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["response"]["media_content_id"] == content_id
    assert payload["response"]["title"] == media.title
    assert payload["timestamp"] == "2026-12-05T12:30:00+00:00"
    assert payload["time"] == "12:30:00"
    assert [
        child["media_content_id"] for child in payload["response"]["children"]
    ] == children


async def test_streamable_api_id_exposes_registered_api(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
    hass_supervisor_access_token: str,
) -> None:
    """Test the keyed endpoint exposes any registered API, not just the configured one."""
    llm.async_register_api(
        hass, MockLLMAPI(hass=hass, id=TEST_LLM_API_ID, name="Test API")
    )

    client = await hass_client()
    mcp_url = str(client.make_url(f"{STREAMABLE_API}/{TEST_LLM_API_ID}"))

    async with mcp_streamable_session(
        hass, mcp_url, hass_supervisor_access_token
    ) as session:
        result = await session.list_prompts()

    assert len(result.prompts) == 1
    assert result.prompts[0].name == "Test API"


@pytest.mark.parametrize("read_only", [True])
async def test_streamable_api_id_ignores_read_only(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
    hass_supervisor_access_token: str,
) -> None:
    """Test the keyed endpoint keeps write controls when the read-only option is on."""
    client = await hass_client()
    mcp_url = str(client.make_url(f"{STREAMABLE_API}/{llm.LLM_API_ASSIST}"))

    async with mcp_streamable_session(
        hass, mcp_url, hass_supervisor_access_token
    ) as session:
        result = await session.list_tools()
        assert "intent__HassTurnOn" in {tool.name for tool in result.tools}

        result = await session.call_tool(
            name="intent__HassTurnOn",
            arguments={"name": "kitchen light"},
        )

    assert not result.is_error
    state = hass.states.get(TEST_ENTITY)
    assert state
    assert state.state == STATE_ON


async def test_streamable_api_id_requires_admin(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test a non-Assist keyed endpoint requires an admin user."""
    llm.async_register_api(
        hass, MockLLMAPI(hass=hass, id=TEST_LLM_API_ID, name="Test API")
    )

    client = await hass_client(hass_read_only_access_token)
    response = await client.post(
        f"{STREAMABLE_API}/{TEST_LLM_API_ID}",
        json=INITIALIZE_MESSAGE,
        headers={"accept": CONTENT_TYPE_JSON},
    )
    assert response.status == HTTPStatus.FORBIDDEN


async def test_streamable_api_id_assist_allows_non_admin(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test the Assist keyed endpoint does not require an admin user."""
    client = await hass_client(hass_read_only_access_token)
    response = await client.post(
        f"{STREAMABLE_API}/{llm.LLM_API_ASSIST}",
        json=INITIALIZE_MESSAGE,
        headers={"accept": CONTENT_TYPE_JSON},
    )
    assert response.status == HTTPStatus.OK


async def test_streamable_api_id_unknown(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the keyed endpoint returns 404 for an unknown API ID."""
    client = await hass_client()
    response = await client.post(
        f"{STREAMABLE_API}/does-not-exist",
        json=INITIALIZE_MESSAGE,
        headers={"accept": CONTENT_TYPE_JSON},
    )
    assert response.status == HTTPStatus.NOT_FOUND
    assert "Unknown LLM API" in await response.text()


@pytest.mark.parametrize(
    ("require_admin", "expected_status"),
    [
        pytest.param(False, HTTPStatus.OK, id="not_required"),
        pytest.param(True, HTTPStatus.FORBIDDEN, id="required"),
    ],
)
async def test_require_admin_option(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    expected_status: HTTPStatus,
) -> None:
    """Test the require admin option applied to a non-admin user."""
    client = await hass_client(hass_read_only_access_token)

    response = await client.post(
        STREAMABLE_API,
        json=INITIALIZE_MESSAGE,
        headers={"accept": CONTENT_TYPE_JSON},
    )
    assert response.status == expected_status


@pytest.mark.parametrize("require_admin", [True])
async def test_require_admin_blocks_sse_endpoints(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test the require admin option applied to the SSE endpoints."""
    client = await hass_client(hass_read_only_access_token)

    response = await client.get(SSE_API)
    assert response.status == HTTPStatus.FORBIDDEN

    response = await client.post(MESSAGES_API.format(session_id="session-id"))
    assert response.status == HTTPStatus.FORBIDDEN


@pytest.mark.parametrize("require_admin", [True])
async def test_require_admin_allows_admin(
    hass: HomeAssistant,
    setup_integration: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test an admin user may use the endpoint that requires an admin."""
    client = await hass_client()

    response = await client.post(
        STREAMABLE_API,
        json=INITIALIZE_MESSAGE,
        headers={"accept": CONTENT_TYPE_JSON},
    )
    assert response.status == HTTPStatus.OK


@pytest.mark.parametrize(
    "method",
    [
        pytest.param("server/discover", id="server_discover"),
        pytest.param("no/such-method", id="unknown_method"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_unsupported_method_returns_method_not_found(
    hass_client: ClientSessionGenerator,
    caplog: pytest.LogCaptureFixture,
    method: str,
) -> None:
    """Test that unsupported methods return JSON-RPC METHOD_NOT_FOUND without log warnings."""
    client = await hass_client()

    response = await client.post(
        STREAMABLE_API,
        json={
            "jsonrpc": "2.0",
            "id": "request-123",
            "method": method,
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                }
            },
        },
        headers={"accept": CONTENT_TYPE_JSON},
    )
    assert response.status == HTTPStatus.OK
    data = await response.json()
    assert data == {
        "jsonrpc": "2.0",
        "id": "request-123",
        "error": {
            "code": -32601,
            "message": "Method not found",
            "data": method,
        },
    }
    assert "Failed to validate request" not in caplog.text
