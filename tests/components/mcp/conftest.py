"""Common fixtures for the Model Context Protocol tests."""

from collections.abc import Generator
import datetime as dt
from typing import Any
from unittest.mock import AsyncMock, patch

from mcp.types import (
    Implementation,
    InitializeResult,
    ListToolsResult,
    ServerCapabilities,
    Tool,
    ToolAnnotations,
    ToolsCapability,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.mcp.const import (
    CONF_AUTHORIZATION_URL,
    CONF_SCOPE,
    CONF_TOKEN_URL,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_HASSIO
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_API_TOKEN, CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

TEST_API_NAME = "Memory Server"
TEST_SERVER_NAME = "memory"
MCP_SERVER_URL = "http://1.1.1.1:8080/mcp"
CLIENT_ID = "test-client-id"
CLIENT_SECRET = "test-client-secret"
AUTH_DOMAIN = "some-auth-domain"
OAUTH_AUTHORIZE_URL = "https://example-auth-server.com/authorize-path"
OAUTH_TOKEN_URL = "https://example-auth-server.com/token-path"
API_TOKEN = "test-api-token"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.mcp.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_sse_client() -> Generator[AsyncMock]:
    """Fixture to mock the MCP client."""
    with patch(
        "homeassistant.components.mcp.coordinator.sse_client"
    ) as mock_sse_client:
        yield mock_sse_client


@pytest.fixture
def mock_http_streamable_client() -> Generator[AsyncMock]:
    """Fixture to mock the MCP client."""
    with patch(
        "homeassistant.components.mcp.coordinator.streamable_http_client"
    ) as mock_streamable_client:
        mock_streamable_client.return_value.__aenter__.return_value = (
            AsyncMock(),
            AsyncMock(),
        )
        yield mock_streamable_client


@pytest.fixture
def mock_mcp_client(
    mock_sse_client: Any, mock_http_streamable_client: Any
) -> Generator[AsyncMock]:
    """Fixture to mock the MCP client."""
    with (
        patch("homeassistant.components.mcp.coordinator.ClientSession") as mock_session,
        patch("homeassistant.components.mcp.coordinator.TIMEOUT", 1),
    ):
        yield mock_session.return_value.__aenter__


@pytest.fixture(name="mcp_session")
def mock_mcp_session(mock_mcp_client: AsyncMock) -> AsyncMock:
    """Fixture for a session with an MCP server that has two tools."""
    session: AsyncMock = mock_mcp_client.return_value
    session.initialize.return_value = InitializeResult(
        protocolVersion="2025-03-26",
        capabilities=ServerCapabilities(tools=ToolsCapability(listChanged=True)),
        serverInfo=Implementation(name=TEST_API_NAME, version="1.0.0"),
    )
    session.list_tools.return_value = ListToolsResult(
        tools=[
            Tool(
                name="search_memory",
                title="Search memory",
                description="Search memory for relevant context based on a query.",
                inputSchema={
                    "type": "object",
                    "required": ["query"],
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "A free text query to search context for.",
                        }
                    },
                },
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
            ),
            Tool(name="save_memory", inputSchema={"type": "object"}),
        ]
    )
    return session


@pytest.fixture(name="config_entry")
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Fixture to load the integration."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: "http://1.1.1.1/sse"},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture(name="config_entry_with_api_token")
def mock_config_entry_with_api_token(hass: HomeAssistant) -> MockConfigEntry:
    """Fixture to load the integration with a token from the app discovery."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_HASSIO,
        unique_id="1234",
        data={CONF_URL: MCP_SERVER_URL, CONF_API_TOKEN: API_TOKEN},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture(name="credential")
async def mock_credential(hass: HomeAssistant) -> None:
    """Fixture that provides the ClientCredential for the test."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(CLIENT_ID, CLIENT_SECRET),
        AUTH_DOMAIN,
    )


@pytest.fixture(name="config_entry_token_expiration")
def mock_config_entry_token_expiration() -> dt.datetime:
    """Fixture to mock the token expiration."""
    return dt_util.utcnow() + dt.timedelta(days=1)


@pytest.fixture(name="config_entry_with_auth")
def mock_config_entry_with_auth(
    hass: HomeAssistant,
    config_entry_token_expiration: dt.datetime,
) -> MockConfigEntry:
    """Fixture to load the integration with authentication."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AUTH_DOMAIN,
        data={
            "auth_implementation": AUTH_DOMAIN,
            CONF_URL: MCP_SERVER_URL,
            CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
            CONF_TOKEN_URL: OAUTH_TOKEN_URL,
            CONF_TOKEN: {
                CONF_ACCESS_TOKEN: "test-access-token",
                "refresh_token": "test-refresh-token",
                "expires_at": config_entry_token_expiration.timestamp(),
            },
            CONF_SCOPE: ["read", "write"],
        },
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)
    return config_entry
