"""Test the Model Context Protocol config flow."""

import asyncio
from collections.abc import Callable
import json
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
import httpx2
from mcp import MCPError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator
import respx
from yarl import URL

from homeassistant import config_entries
from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.mcp import async_get_config_entry_implementation
from homeassistant.components.mcp.application_credentials import (
    McpClientMetadataImplementation,
)
from homeassistant.components.mcp.auth import AuthenticateHeader
from homeassistant.components.mcp.const import (
    CIMD_AUTH_IMPLEMENTATION,
    CIMD_CLIENT_ID,
    CONF_AUTHORIZATION_URL,
    CONF_SCOPE,
    CONF_SLUG,
    CONF_TOKEN_URL,
    DOMAIN,
)
from homeassistant.const import CONF_API_TOKEN, CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util import slugify

from .conftest import (
    AUTH_DOMAIN,
    CLIENT_ID,
    CLIENT_SECRET,
    MCP_SERVER_URL,
    OAUTH_AUTHORIZE_URL,
    OAUTH_TOKEN_URL,
    TEST_API_NAME,
)

MCP_SERVER_BASE_URL = "http://1.1.1.1:8080"
OAUTH_DISCOVERY_ENDPOINT = (
    f"{MCP_SERVER_BASE_URL}/.well-known/oauth-authorization-server/mcp"
)
AUTHORIZATION_SERVER = "https://example-auth-server.com"
OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT = (
    f"{AUTHORIZATION_SERVER}/.well-known/oauth-authorization-server"
)
SCOPES_SUPPORTED = ["profile", "email", "phone"]
OAUTH_PROTECTED_RESOURCE_METADATA_RESPONSE = httpx2.Response(
    status_code=200,
    json={
        "resource": MCP_SERVER_URL,
        "authorization_servers": [
            AUTHORIZATION_SERVER,
        ],
        "scopes_supported": SCOPES_SUPPORTED,
        "bearer_methods_supported": ["header"],
    },
)
OAUTH_SERVER_METADATA_RESPONSE = httpx2.Response(
    status_code=200,
    text=json.dumps(
        {
            "authorization_endpoint": OAUTH_AUTHORIZE_URL,
            "token_endpoint": OAUTH_TOKEN_URL,
            "scopes_supported": ["read", "write"],
        }
    ),
)
SCOPES = ["read", "write"]
CALLBACK_PATH = "/auth/external/callback"
OAUTH_CALLBACK_URL = f"https://example.com{CALLBACK_PATH}"
OAUTH_CODE = "abcd"
ADDON_NAME = "Example MCP Server"
ADDON_DISCOVERY_INFO = HassioServiceInfo(
    config={"addon": ADDON_NAME, CONF_URL: MCP_SERVER_URL},
    name=ADDON_NAME,
    slug="example_mcp_server",
    uuid="1234",
)
ADDON_TOKEN = "test-addon-token"
ADDON_DISCOVERY_INFO_WITH_TOKEN = HassioServiceInfo(
    config={"addon": ADDON_NAME, CONF_URL: MCP_SERVER_URL, CONF_TOKEN: ADDON_TOKEN},
    name=ADDON_NAME,
    slug="example_mcp_server",
    uuid="1234",
)
OAUTH_TOKEN_PAYLOAD = {
    "refresh_token": "mock-refresh-token",
    "access_token": "mock-access-token",
    "type": "Bearer",
    "expires_in": 60,
    "scope": " ".join(SCOPES),
}


def encode_state(hass: HomeAssistant, flow_id: str) -> str:
    """Encode the OAuth JWT."""
    return config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": flow_id,
            "redirect_uri": OAUTH_CALLBACK_URL,
        },
    )


async def test_form_uses_server_title(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_mcp_client: Mock
) -> None:
    """Test the entry title is the display title the server reports."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    response = Mock()
    response.server_info.name = "memory"
    response.server_info.title = TEST_API_NAME
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: MCP_SERVER_URL}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["result"].unique_id is None


async def test_form(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_mcp_client: Mock
) -> None:
    """Test the complete configuration flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["data"] == {
        CONF_URL: MCP_SERVER_URL,
    }
    # Config entry does not have a unique id
    assert result["result"]
    assert result["result"].unique_id is None

    assert len(mock_setup_entry.mock_calls) == 1
    mock_mcp_client.return_value.initialize.assert_called_once()


async def test_form_mcp_client_initialization_timeout(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
) -> None:
    """Test the config flow times out when MCP initialization stalls."""

    async def stalled_initialize() -> None:
        await asyncio.Event().wait()

    mock_mcp_client.return_value.initialize.side_effect = stalled_initialize

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch("homeassistant.components.mcp.config_flow.TIMEOUT", 0.01):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: MCP_SERVER_URL}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "timeout_connect"}

    # Reset the error and make sure the config flow can resume successfully.
    mock_mcp_client.return_value.initialize.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: MCP_SERVER_URL}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "expected_error"),
    [
        (httpx2.TimeoutException("Some timeout"), "timeout_connect"),
        (TimeoutError("Overall timeout"), "timeout_connect"),
        (
            httpx2.HTTPStatusError("", request=None, response=httpx2.Response(500)),
            "cannot_connect",
        ),
        (httpx2.HTTPError("Some HTTP error"), "cannot_connect"),
        (MCPError(-32603, "Internal error"), "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_form_mcp_client_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    side_effect: Exception,
    expected_error: str,
) -> None:
    """Test we handle different client library errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    # Reset the error and make sure the config flow can resume successfully.
    mock_mcp_client.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["data"] == {
        CONF_URL: MCP_SERVER_URL,
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "user_input",
    [
        ({CONF_URL: "not a url"}),
        ({CONF_URL: "rtsp://1.1.1.1"}),
    ],
)
async def test_input_form_validation_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    user_input: dict[str, Any],
) -> None:
    """Test we handle invalid auth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_URL: "invalid_url"}

    # Reset the error and make sure the config flow can resume successfully.
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["data"] == {
        CONF_URL: MCP_SERVER_URL,
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_unique_url(hass: HomeAssistant, mock_mcp_client: Mock) -> None:
    """Test that the same url cannot be configured twice."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: MCP_SERVER_URL},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_server_missing_capbilities(
    hass: HomeAssistant, mock_mcp_client: Mock
) -> None:
    """Test we handle different client library errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    response.capabilities.tools = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_capabilities"


@respx.mock
@pytest.mark.usefixtures("mock_setup_entry")
async def test_oauth_discovery_flow_without_credentials(
    hass: HomeAssistant, mock_mcp_client: Mock
) -> None:
    """Test OAuth discoveryflow when user has no credentials yet."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 indicating the client needs to authenticate
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    # Prepare the OAuth Server metadata
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    # The config flow will abort and the user will be taken to the
    # application credentials UI to enter their credentials.
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


async def perform_oauth_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    result: config_entries.ConfigFlowResult,
    authorize_url: str = OAUTH_AUTHORIZE_URL,
    token_url: str = OAUTH_TOKEN_URL,
    scopes: list[str] | None = None,
    resource: str = MCP_SERVER_URL,
    client_id: str = CLIENT_ID,
    redirect_uri: str = OAUTH_CALLBACK_URL,
) -> config_entries.ConfigFlowResult:
    """Perform the common steps of the OAuth flow.

    Expects to be called from the step where the user selects credentials.
    """
    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": redirect_uri,
        },
    )
    parsed_url = URL(result["url"])
    assert str(parsed_url.with_query(None)) == authorize_url
    query = dict(parsed_url.query)
    code_challenge = query.pop("code_challenge")
    assert code_challenge
    expected_query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge_method": "S256",
        "resource": resource,
        # Asked for so the server hands back a refresh token
        "access_type": "offline",
        "prompt": "consent",
    }
    if scopes:
        expected_query["scope"] = " ".join(scopes)
    assert query == expected_query

    client = await hass_client_no_auth()
    resp = await client.get(f"{CALLBACK_PATH}?code={OAUTH_CODE}&state={state}")
    assert resp.status == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    aioclient_mock.post(
        token_url,
        json=OAUTH_TOKEN_PAYLOAD,
    )

    return result


@pytest.mark.usefixtures(
    "credential",
    "current_request_with_host",
    "disable_mock_zeroconf_resolver",
    "mock_async_zeroconf",
)
@respx.mock
async def test_oauth_token_requests_do_not_send_cookies(
    hass: HomeAssistant,
    mock_mcp_client: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    aiohttp_server: Callable[[], TestServer],
) -> None:
    """Verify both MCP token grants reach the endpoint without cookies."""
    requests: list[tuple[str, str | None]] = []

    async def token_endpoint(request: web.Request) -> web.Response:
        form = await request.post()
        requests.append((str(form["grant_type"]), request.headers.get("Cookie")))
        response = web.json_response(OAUTH_TOKEN_PAYLOAD)
        response.set_cookie("session", "from-token-endpoint")
        return response

    app = web.Application()
    app.router.add_post("/token", token_endpoint)
    server = await aiohttp_server(app)
    token_url = server.make_url("/token").with_host("localhost")
    ordinary_session = async_get_clientsession(hass)
    ordinary_session.cookie_jar.update_cookies({"session": "existing"}, token_url)
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=httpx2.Response(
            200,
            json={
                "authorization_endpoint": OAUTH_AUTHORIZE_URL,
                "token_endpoint": str(token_url),
            },
        )
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: MCP_SERVER_URL}
    )
    assert result["step_id"] == "credentials_choice"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pick_implementation"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    state = URL(result["url"]).query["state"]
    client = await hass_client_no_auth()
    async with client.get(
        f"{CALLBACK_PATH}?code={OAUTH_CODE}&state={state}"
    ) as response:
        assert response.status == 200

    mock_mcp_client.side_effect = None
    session = mock_mcp_client.return_value
    session.initialize.return_value.server_info.name = TEST_API_NAME
    session.initialize.return_value.server_info.title = None
    session.list_tools.return_value.tools = []
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, CONF_TOKEN: {**entry.data[CONF_TOKEN], "expires_at": 0}},
    )
    assert await hass.config_entries.async_reload(entry.entry_id)

    async with ordinary_session.post(
        token_url, data={"grant_type": "ordinary"}
    ) as response:
        assert response.status == 200

    assert requests == [
        ("authorization_code", None),
        ("refresh_token", None),
        ("ordinary", "session=existing"),
    ]


@pytest.mark.parametrize(
    (
        "oauth_server_metadata_response",
        "expected_authorize_url",
        "expected_token_url",
        "scopes",
    ),
    [
        (OAUTH_SERVER_METADATA_RESPONSE, OAUTH_AUTHORIZE_URL, OAUTH_TOKEN_URL, SCOPES),
        (
            httpx2.Response(
                status_code=200,
                text=json.dumps(
                    {
                        "authorization_endpoint": "/authorize-path",
                        "token_endpoint": "/token-path",
                    }
                ),
            ),
            f"{MCP_SERVER_BASE_URL}/authorize-path",
            f"{MCP_SERVER_BASE_URL}/token-path",
            None,
        ),
        (
            httpx2.Response(status_code=404),
            f"{MCP_SERVER_BASE_URL}/authorize",
            f"{MCP_SERVER_BASE_URL}/token",
            None,
        ),
    ],
    ids=(
        "discovery",
        "relative_paths",
        "no_discovery_metadata",
    ),
)
@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
async def test_authentication_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    oauth_server_metadata_response: httpx2.Response,
    expected_authorize_url: str,
    expected_token_url: str,
    scopes: list[str] | None,
) -> None:
    """Test for an OAuth authentication flow for an MCP server."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 indicating the client needs to authenticate
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    # Prepare the OAuth Server metadata
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=oauth_server_metadata_response
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "next_step_id": "pick_implementation",
        },
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    code_challenge = URL(result["url"]).query["code_challenge"]
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        authorize_url=expected_authorize_url,
        token_url=expected_token_url,
        scopes=scopes,
    )

    # Client now accepts credentials
    mock_mcp_client.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["result"].unique_id is None
    data = result["data"]
    token = data.pop(CONF_TOKEN)
    assert data == {
        "auth_implementation": AUTH_DOMAIN,
        CONF_URL: MCP_SERVER_URL,
        CONF_AUTHORIZATION_URL: expected_authorize_url,
        CONF_TOKEN_URL: expected_token_url,
        CONF_SCOPE: scopes,
    }
    assert token
    token.pop("expires_at")
    assert token == OAUTH_TOKEN_PAYLOAD

    assert len(aioclient_mock.mock_calls) == 1
    token_request_data = aioclient_mock.mock_calls[0][2]
    assert (
        config_entry_oauth2_flow.LocalOAuth2ImplementationWithPkce.compute_code_challenge(
            token_request_data["code_verifier"]
        )
        == code_challenge
    )
    assert token_request_data == {
        "grant_type": "authorization_code",
        "code": OAUTH_CODE,
        "redirect_uri": OAUTH_CALLBACK_URL,
        "code_verifier": token_request_data["code_verifier"],
        "resource": MCP_SERVER_URL,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }

    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
@pytest.mark.parametrize(
    ("authenticate_header", "resource_metadata_url", "expected_scopes"),
    [
        (
            'Bearer error="invalid_token", resource_metadata="https://example.com/custom-discovery"',
            "https://example.com/custom-discovery",
            SCOPES_SUPPORTED,
        ),
        (
            'Bearer error="invalid_token", resource_metadata="/custom-discovery"',
            f"{MCP_SERVER_BASE_URL}/custom-discovery",
            SCOPES_SUPPORTED,
        ),
        (
            'Bearer error="invalid_token",'
            ' resource_metadata="https://example.com/custom-discovery"'
            ' scope="read write"',
            "https://example.com/custom-discovery",
            ["read", "write"],
        ),
    ],
    ids=[
        "absolute_url",
        "relative_url",
        "with_scopes",
    ],
)
async def test_authentication_discovery_via_header(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    authenticate_header: str,
    resource_metadata_url: str,
    expected_scopes: list[str],
) -> None:
    """Test for an OAuth discovery flow using the WWW-Authenticate header."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 when first trying to connect via config
    # flow validate_input. The response value has a WWW-Authenticate
    # header with a full URL for the resource metadata.
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={
                "WWW-Authenticate": authenticate_header,
            },
        ),
    )

    # Discovery process starts. It hits the custom discovery URL directly.
    respx.get(resource_metadata_url).mock(
        return_value=OAUTH_PROTECTED_RESOURCE_METADATA_RESPONSE
    )
    respx.get(OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    # Should proceed to credentials choice
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "next_step_id": "pick_implementation",
        },
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        authorize_url=OAUTH_AUTHORIZE_URL,
        token_url=OAUTH_TOKEN_URL,
        scopes=expected_scopes,
    )

    # Client now accepts credentials
    mock_mcp_client.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    data = result["data"]
    token = data.pop(CONF_TOKEN)
    assert data == {
        "auth_implementation": AUTH_DOMAIN,
        CONF_URL: MCP_SERVER_URL,
        CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
        CONF_TOKEN_URL: OAUTH_TOKEN_URL,
        CONF_SCOPE: expected_scopes,
    }
    assert token
    token.pop("expires_at")
    assert token == OAUTH_TOKEN_PAYLOAD

    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
@respx.mock
@pytest.mark.parametrize(
    ("resource_metadata"),
    [
        {
            "authorization_servers": [
                AUTHORIZATION_SERVER,
            ],
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        },
        {
            "resource": "https://different-resource.com",
            "authorization_servers": [
                AUTHORIZATION_SERVER,
            ],
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        },
        {
            "resource": MCP_SERVER_URL,
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        },
        {
            "resource": "http://[::1",
            "authorization_servers": [
                AUTHORIZATION_SERVER,
            ],
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        },
        {
            "resource": f"{MCP_SERVER_URL}#fragment",
            "authorization_servers": [
                AUTHORIZATION_SERVER,
            ],
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        },
        {
            "resource": "/mcp",
            "authorization_servers": [
                AUTHORIZATION_SERVER,
            ],
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        },
    ],
    ids=[
        "missing_resource",
        "mismatched_resource",
        "no_authorization_servers",
        "invalid_resource_url",
        "resource_with_fragment",
        "relative_resource",
    ],
)
async def test_invalid_protected_resource_metadata(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    resource_metadata: dict[str, Any],
) -> None:
    """Test for an OAuth discovery flow using the WWW-Authenticate header."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 when first trying to connect via config
    # flow validate_input. The response value has a WWW-Authenticate
    # header with a full URL for the resource metadata.
    resource_metadata_url = "https://example.com/custom-discovery"
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={
                "WWW-Authenticate": (
                    'Bearer error="invalid_token",'
                    f' resource_metadata="{resource_metadata_url}"'
                ),
            },
        ),
    )

    # Discovery process starts. It hits the custom discovery URL directly.
    respx.get(resource_metadata_url).mock(
        return_value=httpx2.Response(
            status_code=200,
            json=resource_metadata,
        )
    )
    parsed_server = URL(MCP_SERVER_URL)
    for fallback_url in (
        str(
            parsed_server.with_path(
                f"/.well-known/oauth-protected-resource{parsed_server.path}"
            )
        ),
        str(parsed_server.with_path("/.well-known/oauth-protected-resource")),
    ):
        respx.get(fallback_url).mock(return_value=httpx2.Response(status_code=404))
    respx.get(OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "cannot_connect"


@pytest.mark.parametrize(
    ("side_effect", "expected_error"),
    [
        (httpx2.TimeoutException("Some timeout"), "timeout_connect"),
        (
            httpx2.HTTPStatusError("", request=None, response=httpx2.Response(500)),
            "cannot_connect",
        ),
        (httpx2.HTTPError("Some HTTP error"), "cannot_connect"),
        (Exception, "unknown"),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
@respx.mock
async def test_oauth_discovery_failure(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    side_effect: Exception,
    expected_error: str,
) -> None:
    """Test for an OAuth authentication flow for an MCP server."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 indicating the client needs to authenticate
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    # Prepare the OAuth Server metadata
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(side_effect=side_effect)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_error


@pytest.mark.parametrize(
    ("side_effect", "expected_error"),
    [
        (httpx2.TimeoutException("Some timeout"), "timeout_connect"),
        (
            httpx2.HTTPStatusError("", request=None, response=httpx2.Response(500)),
            "cannot_connect",
        ),
        (httpx2.HTTPError("Some HTTP error"), "cannot_connect"),
        (MCPError(-32603, "Internal error"), "cannot_connect"),
        (Exception, "unknown"),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
@respx.mock
async def test_authentication_flow_server_failure_abort(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    side_effect: Exception,
    expected_error: str,
) -> None:
    """Test for an OAuth authentication flow for an MCP server."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 indicating the client needs to authenticate
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    # Prepare the OAuth Server metadata
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "next_step_id": "pick_implementation",
        },
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES,
    )

    # Client fails with an error
    mock_mcp_client.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_error


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
@respx.mock
async def test_authentication_flow_server_missing_tool_capabilities(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test for an OAuth authentication flow for an MCP server."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # MCP Server returns 401 indicating the client needs to authenticate
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    # Prepare the OAuth Server metadata
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MCP_SERVER_URL,
        },
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "next_step_id": "pick_implementation",
        },
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES,
    )

    # Client can now authenticate
    mock_mcp_client.side_effect = None

    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    response.capabilities.tools = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_capabilities"


@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
async def test_reauth_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    config_entry_with_auth: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test for an OAuth authentication flow for an MCP server."""
    config_entry_with_auth.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    result = await perform_oauth_flow(
        hass, aioclient_mock, hass_client_no_auth, result, scopes=SCOPES
    )

    # Verify we can connect to the server
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    assert config_entry_with_auth.unique_id == AUTH_DOMAIN
    assert config_entry_with_auth.title == TEST_API_NAME
    data = {**config_entry_with_auth.data}
    token = data.pop(CONF_TOKEN)
    assert data == {
        "auth_implementation": AUTH_DOMAIN,
        CONF_URL: MCP_SERVER_URL,
        CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
        CONF_TOKEN_URL: OAUTH_TOKEN_URL,
        CONF_SCOPE: ["read", "write"],
    }
    assert token
    token.pop("expires_at")
    assert token == OAUTH_TOKEN_PAYLOAD

    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
async def test_reauth_flow_upgrade_to_oauth(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test reauth flow upgrading a no-auth entry to OAuth."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: MCP_SERVER_URL},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    auth_header = AuthenticateHeader(
        resource_metadata_url="https://example.com/custom-discovery",
        scopes=SCOPES_SUPPORTED,
    )

    # Start reauth flow passing auth_header
    config_entry.async_start_reauth(hass, data={"auth_header": auth_header})
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    # Mock discovery URLs (bypassing connection validation)
    respx.get("https://example.com/custom-discovery").mock(
        return_value=OAUTH_PROTECTED_RESOURCE_METADATA_RESPONSE
    )
    respx.get(OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    # Click Submit on reauth_confirm
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    # Flow should proceed to credentials choice
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "next_step_id": "pick_implementation",
        },
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        authorize_url=OAUTH_AUTHORIZE_URL,
        token_url=OAUTH_TOKEN_URL,
        scopes=SCOPES_SUPPORTED,
    )

    # Verify we can connect to the server now with the token
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    # Return success for validation in async_oauth_create_entry
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    assert config_entry.unique_id is None
    assert config_entry.title == TEST_API_NAME
    data = {**config_entry.data}
    token = data.pop(CONF_TOKEN)
    assert data == {
        "auth_implementation": AUTH_DOMAIN,
        CONF_URL: MCP_SERVER_URL,
        CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
        CONF_TOKEN_URL: OAUTH_TOKEN_URL,
        CONF_SCOPE: SCOPES_SUPPORTED,
    }
    assert token
    token.pop("expires_at")
    assert token == OAUTH_TOKEN_PAYLOAD

    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
async def test_reauth_flow_upgrade_to_oauth_no_auth_header(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test reauth flow upgrading a no-auth entry to OAuth when no auth header is passed (fallback)."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: MCP_SERVER_URL},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    # Start reauth flow without passing auth_header
    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    # Mock discovery on the default server URL (since there is no auth_header)
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    # Click Submit on reauth_confirm
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    # Flow should proceed directly to credentials choice menu (without validate_input)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"


@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
async def test_reauth_flow_missing_implementation(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test reauth recovers when the stored implementation was removed."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": "removed",
            CONF_URL: MCP_SERVER_URL,
            CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
            CONF_TOKEN_URL: OAUTH_TOKEN_URL,
        },
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    # Instead of erroring out, the user can pick or create credentials again
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "pick_implementation"},
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        authorize_url=OAUTH_AUTHORIZE_URL,
        token_url=OAUTH_TOKEN_URL,
        scopes=SCOPES,
    )

    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    # The entry now points at an implementation that exists again
    assert config_entry.data["auth_implementation"] == AUTH_DOMAIN
    assert config_entry.data[CONF_TOKEN]
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("discovery_info", "expected_data", "expected_authorization"),
    [
        pytest.param(
            ADDON_DISCOVERY_INFO,
            {CONF_URL: MCP_SERVER_URL, CONF_SLUG: ADDON_DISCOVERY_INFO.slug},
            None,
            id="no_token",
        ),
        pytest.param(
            ADDON_DISCOVERY_INFO_WITH_TOKEN,
            {
                CONF_URL: MCP_SERVER_URL,
                CONF_API_TOKEN: ADDON_TOKEN,
                CONF_SLUG: ADDON_DISCOVERY_INFO.slug,
            },
            f"Bearer {ADDON_TOKEN}",
            id="token",
        ),
    ],
)
async def test_hassio_discovery_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    mock_http_streamable_client: Mock,
    discovery_info: HassioServiceInfo,
    expected_data: dict[str, str],
    expected_authorization: str | None,
) -> None:
    """Test the discovery flow for an MCP server provided by an app."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=discovery_info,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["description_placeholders"] == {"addon": ADDON_NAME}
    flows = hass.config_entries.flow.async_progress()
    assert flows[0]["context"]["title_placeholders"] == {"name": ADDON_NAME}

    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["data"] == expected_data
    http_client = mock_http_streamable_client.call_args.kwargs["http_client"]
    assert http_client.headers.get("Authorization") == expected_authorization
    # The discovery uuid lets Supervisor remove the entry with the app
    assert result["result"]
    assert result["result"].unique_id == ADDON_DISCOVERY_INFO.uuid
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="missing_url"),
        pytest.param({CONF_URL: "not a url"}, id="invalid_url"),
        pytest.param({CONF_URL: "http://[::1/mcp"}, id="unparsable_url"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_invalid_url(
    hass: HomeAssistant, config: dict[str, Any]
) -> None:
    """Test an app that sends discovery info without a usable URL."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=config,
            name=ADDON_NAME,
            slug="example_mcp_server",
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery_info"


@pytest.mark.parametrize(
    ("entry_data", "discovery_info", "expected_data"),
    [
        pytest.param(
            {CONF_URL: "http://1.1.1.1:9999/mcp"},
            ADDON_DISCOVERY_INFO,
            {CONF_URL: MCP_SERVER_URL},
            id="app_moved",
        ),
        pytest.param(
            {CONF_URL: MCP_SERVER_URL},
            ADDON_DISCOVERY_INFO,
            {CONF_URL: MCP_SERVER_URL},
            id="app_restarted",
        ),
        pytest.param(
            {CONF_URL: MCP_SERVER_URL},
            ADDON_DISCOVERY_INFO_WITH_TOKEN,
            {CONF_URL: MCP_SERVER_URL, CONF_API_TOKEN: ADDON_TOKEN},
            id="token_added",
        ),
        pytest.param(
            {CONF_URL: MCP_SERVER_URL, CONF_API_TOKEN: "old-token"},
            ADDON_DISCOVERY_INFO_WITH_TOKEN,
            {CONF_URL: MCP_SERVER_URL, CONF_API_TOKEN: ADDON_TOKEN},
            id="token_changed",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_updates_entry(
    hass: HomeAssistant,
    entry_data: dict[str, str],
    discovery_info: HassioServiceInfo,
    expected_data: dict[str, str],
) -> None:
    """Test discovery of an already configured app keeps its entry up to date."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDON_DISCOVERY_INFO.uuid,
        data=entry_data,
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=discovery_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data == expected_data


@pytest.mark.parametrize(
    "unique_id",
    [
        pytest.param(ADDON_DISCOVERY_INFO.uuid, id="same_uuid"),
        pytest.param("old-uuid", id="new_uuid"),
    ],
)
@pytest.mark.parametrize(
    "state",
    [
        config_entries.ConfigEntryState.LOADED,
        config_entries.ConfigEntryState.SETUP_RETRY,
        config_entries.ConfigEntryState.SETUP_ERROR,
        config_entries.ConfigEntryState.SETUP_IN_PROGRESS,
    ],
)
async def test_hassio_discovery_new_token_reloads_entry(
    hass: HomeAssistant, state: config_entries.ConfigEntryState, unique_id: str
) -> None:
    """Test a new token from the app reloads the entry so it gets used."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_HASSIO,
        unique_id=unique_id,
        data={
            CONF_URL: MCP_SERVER_URL,
            CONF_API_TOKEN: "old-token",
            CONF_SLUG: ADDON_DISCOVERY_INFO.slug,
        },
        title=TEST_API_NAME,
        state=state,
    )
    config_entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HASSIO},
            data=ADDON_DISCOVERY_INFO_WITH_TOKEN,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.unique_id == ADDON_DISCOVERY_INFO.uuid
    assert config_entry.data[CONF_API_TOKEN] == ADDON_TOKEN
    mock_reload.assert_called_once_with(config_entry.entry_id)


@pytest.mark.parametrize(
    ("entry_data", "discovery_info", "expected_data"),
    [
        pytest.param(
            {
                CONF_URL: "http://1.1.1.1:8080/mcp/secret",
                CONF_API_TOKEN: "old-token",
                CONF_SLUG: ADDON_DISCOVERY_INFO.slug,
            },
            ADDON_DISCOVERY_INFO_WITH_TOKEN,
            {
                CONF_URL: MCP_SERVER_URL,
                CONF_API_TOKEN: ADDON_TOKEN,
                CONF_SLUG: ADDON_DISCOVERY_INFO.slug,
            },
            id="app_moved",
        ),
        pytest.param(
            {CONF_URL: MCP_SERVER_URL, CONF_SLUG: ADDON_DISCOVERY_INFO.slug},
            ADDON_DISCOVERY_INFO,
            {CONF_URL: MCP_SERVER_URL, CONF_SLUG: ADDON_DISCOVERY_INFO.slug},
            id="unchanged",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_new_uuid_updates_entry(
    hass: HomeAssistant,
    entry_data: dict[str, str],
    discovery_info: HassioServiceInfo,
    expected_data: dict[str, str],
) -> None:
    """Test an app that sends its discovery again with a new uuid keeps its entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_HASSIO,
        unique_id="old-uuid",
        data=entry_data,
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=discovery_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.unique_id == ADDON_DISCOVERY_INFO.uuid
    assert config_entry.data == expected_data


@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_other_app(hass: HomeAssistant) -> None:
    """Test discovery of another app leaves the existing app entry alone."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_HASSIO,
        unique_id="5678",
        data={CONF_URL: "http://1.1.1.1:9999/mcp", CONF_SLUG: "other_mcp_server"},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=ADDON_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert config_entry.unique_id == "5678"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_already_configured(hass: HomeAssistant) -> None:
    """Test the discovered MCP server is already configured."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: MCP_SERVER_URL},
        title=TEST_API_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=ADDON_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("side_effect", "expected_reason"),
    [
        (httpx2.TimeoutException("Some timeout"), "timeout_connect"),
        (
            httpx2.HTTPStatusError("", request=None, response=httpx2.Response(500)),
            "cannot_connect",
        ),
        (httpx2.HTTPError("Some HTTP error"), "cannot_connect"),
        (MCPError(-32603, "Internal error"), "cannot_connect"),
        (Exception, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_mcp_client_error(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    side_effect: Exception,
    expected_reason: str,
) -> None:
    """Test the discovered MCP server cannot be reached."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=ADDON_DISCOVERY_INFO,
    )
    mock_mcp_client.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason


@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_missing_capabilities(
    hass: HomeAssistant, mock_mcp_client: Mock
) -> None:
    """Test the discovered MCP server does not support tools."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=ADDON_DISCOVERY_INFO,
    )
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    response.capabilities.tools = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_capabilities"


@pytest.mark.parametrize(
    ("discovery_info", "expected_authorization"),
    [
        pytest.param(ADDON_DISCOVERY_INFO, None, id="no_token"),
        pytest.param(
            ADDON_DISCOVERY_INFO_WITH_TOKEN,
            f"Bearer {ADDON_TOKEN}",
            id="token_rejected",
        ),
    ],
)
@respx.mock
@pytest.mark.usefixtures("mock_setup_entry")
async def test_hassio_discovery_requires_authentication(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    mock_http_streamable_client: Mock,
    discovery_info: HassioServiceInfo,
    expected_authorization: str | None,
) -> None:
    """Test the discovered MCP server continues into the OAuth flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=discovery_info,
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    http_client = mock_http_streamable_client.call_args.kwargs["http_client"]
    assert http_client.headers.get("Authorization") == expected_authorization
    # The user is taken to the application credentials UI to enter credentials.
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


@pytest.mark.usefixtures("current_request_with_host")
@respx.mock
async def test_hassio_discovery_authentication_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an OAuth flow for a discovered MCP server keeps the discovery uuid."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=ADDON_DISCOVERY_INFO,
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "pick_implementation"},
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES,
    )

    mock_mcp_client.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"]
    assert result["result"].unique_id == ADDON_DISCOVERY_INFO.uuid
    assert len(mock_setup_entry.mock_calls) == 1


def _resource_metadata_fallbacks() -> tuple[str, str]:
    """Return the path-inserted and root protected-resource URLs."""
    parsed_server = URL(MCP_SERVER_URL)
    return (
        str(
            parsed_server.with_path(
                f"/.well-known/oauth-protected-resource{parsed_server.path}"
            )
        ),
        str(parsed_server.with_path("/.well-known/oauth-protected-resource")),
    )


@pytest.mark.usefixtures("mock_setup_entry")
@respx.mock
async def test_header_resource_metadata_beats_a_mismatched_root_document(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
) -> None:
    """The header document is used when the root document describes another path."""
    path_url = "http://1.1.1.1:8080/mcp/babybuddy"
    header_url = (
        "http://1.1.1.1:8080/.well-known/oauth-protected-resource/mcp/babybuddy"
    )
    root_url = "http://1.1.1.1:8080/.well-known/oauth-protected-resource"
    auth_server = "https://babybuddy-auth.example"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{header_url}"'},
        ),
    )
    respx.get(header_url).mock(
        return_value=httpx2.Response(
            200,
            json={
                "resource": path_url,
                "authorization_servers": [auth_server],
            },
        )
    )
    respx.get(root_url).mock(
        return_value=httpx2.Response(
            200,
            json={
                "resource": MCP_SERVER_URL,
                "authorization_servers": ["https://root-auth.example"],
            },
        )
    )
    respx.get(f"{auth_server}/.well-known/oauth-authorization-server").mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: path_url},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"
    fetched = [str(call.request.url) for call in respx.calls]
    assert header_url in fetched
    assert f"{auth_server}/.well-known/oauth-authorization-server" in fetched
    assert not any(call.startswith("https://root-auth.example") for call in fetched)


@pytest.mark.parametrize(
    "header_document",
    [
        pytest.param(httpx2.Response(200, text="not-json"), id="not_json"),
        pytest.param(
            httpx2.Response(
                200,
                json={
                    "resource": "http://1.1.1.1:8080/other",
                    "authorization_servers": ["https://other.example"],
                },
            ),
            id="mismatched_resource",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
@respx.mock
async def test_resource_metadata_falls_back_after_an_unusable_header_document(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    header_document: httpx2.Response,
) -> None:
    """An unusable header document is skipped in favor of the path document."""
    header_url = "https://example.com/custom-discovery"
    path_url, root_url = _resource_metadata_fallbacks()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{header_url}"'},
        ),
    )
    respx.get(header_url).mock(return_value=header_document)
    respx.get(path_url).mock(return_value=OAUTH_PROTECTED_RESOURCE_METADATA_RESPONSE)
    respx.get(root_url).mock(return_value=httpx2.Response(status_code=404))
    respx.get(OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MCP_SERVER_URL},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"
    fetched = [str(call.request.url) for call in respx.calls]
    assert header_url in fetched
    assert path_url in fetched


@pytest.mark.parametrize(
    ("transport_error", "reason"),
    [
        (httpx2.TimeoutException("slow"), "timeout_connect"),
        (httpx2.ConnectError("down"), "cannot_connect"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
@respx.mock
async def test_resource_metadata_keeps_a_transport_error(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    transport_error: Exception,
    reason: str,
) -> None:
    """A transport error is reported when no metadata document was invalid."""
    header_url = "https://example.com/custom-discovery"
    path_url, root_url = _resource_metadata_fallbacks()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{header_url}"'},
        ),
    )
    respx.get(header_url).mock(side_effect=transport_error)
    respx.get(path_url).mock(return_value=httpx2.Response(status_code=404))
    respx.get(root_url).mock(return_value=httpx2.Response(status_code=404))

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MCP_SERVER_URL},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_setup_entry")
@respx.mock
async def test_resource_metadata_unexpected_fetch_result(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A fetch result that is not a response or an error is logged."""
    header_url = "https://example.com/custom-discovery"
    path_url, root_url = _resource_metadata_fallbacks()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{header_url}"'},
        ),
    )

    def cancel(request: httpx2.Request) -> httpx2.Response:
        raise asyncio.CancelledError

    for url in (header_url, path_url, root_url):
        respx.get(url).mock(side_effect=cancel)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MCP_SERVER_URL},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert "Unexpected fetch result: CancelledError" in caplog.text


@pytest.mark.parametrize(
    ("raw_url", "metadata_resource", "canonical_url"),
    [
        pytest.param(
            "https://user:secret@Example.COM:443/mcp#fragment",
            "https://example.com/mcp",
            "https://example.com/mcp",
            id="userinfo_and_fragment",
        ),
        pytest.param(
            "https://example.com:443/mcp",
            "https://example.com:443/mcp",
            "https://example.com/mcp",
            id="explicit_default_port",
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "credential", "mock_setup_entry")
@respx.mock
async def test_authentication_flow_canonicalizes_resource_uri(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    raw_url: str,
    metadata_resource: str,
    canonical_url: str,
) -> None:
    """Test resource URI strips userinfo and fragments and normalizes host/port."""
    header_url = "https://example.com/custom-discovery"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required",
        request=None,
        response=httpx2.Response(
            401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{header_url}"'},
        ),
    )
    respx.get(header_url).mock(
        return_value=httpx2.Response(
            status_code=200,
            json={
                "resource": metadata_resource,
                "authorization_servers": [AUTHORIZATION_SERVER],
                "scopes_supported": SCOPES_SUPPORTED,
            },
        )
    )
    respx.get(OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT).mock(
        return_value=OAUTH_SERVER_METADATA_RESPONSE
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: raw_url},
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "pick_implementation"},
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert "secret" not in result["url"]
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES_SUPPORTED,
        resource=canonical_url,
    )

    mock_mcp_client.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(aioclient_mock.mock_calls) == 1
    assert aioclient_mock.mock_calls[0][2]["resource"] == canonical_url


def _enable_my_home_assistant(hass: HomeAssistant) -> None:
    """Mark My Home Assistant as loaded.

    The published client metadata document uses the My Home Assistant redirect
    URL, so the config flow only offers that path when the integration is loaded.
    """
    hass.config.components.add("my")


def _oauth_server_metadata(**extra: Any) -> httpx2.Response:
    """Return authorization server metadata, optionally with extra fields."""
    payload: dict[str, Any] = {
        "authorization_endpoint": OAUTH_AUTHORIZE_URL,
        "token_endpoint": OAUTH_TOKEN_URL,
        "scopes_supported": ["read", "write"],
    }
    payload.update(extra)
    return httpx2.Response(200, json=payload)


async def _start_oauth_discovery(
    hass: HomeAssistant, mock_mcp_client: Mock, metadata: httpx2.Response
) -> config_entries.ConfigFlowResult:
    """Run user setup until OAuth discovery finishes."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_mcp_client.side_effect = httpx2.HTTPStatusError(
        "Authentication required", request=None, response=httpx2.Response(401)
    )
    respx.get(OAUTH_DISCOVERY_ENDPOINT).mock(return_value=metadata)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: MCP_SERVER_URL}
    )


def _mcp_server_ready(mock_mcp_client: Mock) -> None:
    """Make the mocked MCP server accept the next connection."""
    mock_mcp_client.side_effect = None
    response = Mock()
    response.server_info.name = TEST_API_NAME
    response.server_info.title = None
    mock_mcp_client.return_value.initialize.return_value = response


def _client_metadata_entry() -> MockConfigEntry:
    """Return a config entry that authenticates with the metadata client."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": CIMD_AUTH_IMPLEMENTATION,
            CONF_URL: MCP_SERVER_URL,
            CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
            CONF_TOKEN_URL: OAUTH_TOKEN_URL,
            CONF_SCOPE: SCOPES,
            CONF_TOKEN: {
                "access_token": "test-access-token",
                "refresh_token": "test-refresh-token",
                "expires_in": 60,
            },
        },
        title=TEST_API_NAME,
    )


def test_client_metadata_constants() -> None:
    """The published client id is the URL that serves the metadata document."""
    assert CIMD_CLIENT_ID == "https://www.home-assistant.io/mcp/oauth-client.json"
    assert CIMD_AUTH_IMPLEMENTATION == "mcp.client_metadata"


@respx.mock
@pytest.mark.usefixtures("mock_setup_entry")
async def test_client_metadata_document_creates_an_entry(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A server that supports client id metadata can use the Home Assistant client."""
    _enable_my_home_assistant(hass)
    result = await _start_oauth_discovery(
        hass,
        mock_mcp_client,
        _oauth_server_metadata(client_id_metadata_document_supported=True),
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"
    assert result["menu_options"] == ["client_metadata", "new_credentials"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "client_metadata"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    query = URL(result["url"]).query
    assert query["client_id"] == CIMD_CLIENT_ID
    assert query["redirect_uri"] == config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"]
    assert query["resource"] == MCP_SERVER_URL
    assert query["scope"] == "read write"
    assert "POST" not in [call.request.method for call in respx.calls]

    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES,
        client_id=CIMD_CLIENT_ID,
        redirect_uri=config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH,
    )
    _mcp_server_ready(mock_mcp_client)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_API_NAME
    assert result["result"].unique_id is None
    assert result["data"]["auth_implementation"] == CIMD_AUTH_IMPLEMENTATION
    assert result["data"][CONF_URL] == MCP_SERVER_URL
    assert result["data"][CONF_SCOPE] == ["read", "write"]
    result["data"].pop(CONF_TOKEN)

    _method, _url, body, _headers = aioclient_mock.mock_calls[0]
    assert body["client_id"] == CIMD_CLIENT_ID
    assert body["resource"] == MCP_SERVER_URL
    assert "code_verifier" in body
    assert "client_secret" not in body


@pytest.mark.parametrize(
    "supported",
    [False, "true", 1, None],
)
@respx.mock
async def test_client_metadata_is_not_used_unless_explicitly_supported(
    hass: HomeAssistant, mock_mcp_client: Mock, supported: Any
) -> None:
    """Only a JSON true enables the published client id."""
    _enable_my_home_assistant(hass)
    result = await _start_oauth_discovery(
        hass,
        mock_mcp_client,
        _oauth_server_metadata(client_id_metadata_document_supported=supported),
    )
    assert result["reason"] == "missing_credentials"


@respx.mock
async def test_client_metadata_requires_my_home_assistant(
    hass: HomeAssistant, mock_mcp_client: Mock
) -> None:
    """Client metadata is not used when My Home Assistant is disabled."""
    result = await _start_oauth_discovery(
        hass,
        mock_mcp_client,
        _oauth_server_metadata(client_id_metadata_document_supported=True),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


@respx.mock
async def test_credentials_choice_offers_client_metadata(
    hass: HomeAssistant, mock_mcp_client: Mock, credential: None
) -> None:
    """A credential stored for another server does not hide the metadata client."""
    _enable_my_home_assistant(hass)
    result = await _start_oauth_discovery(
        hass,
        mock_mcp_client,
        _oauth_server_metadata(client_id_metadata_document_supported=True),
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"
    assert result["menu_options"] == [
        "client_metadata",
        "pick_implementation",
        "new_credentials",
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "client_metadata"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    query = URL(result["url"]).query
    assert query["client_id"] == CIMD_CLIENT_ID
    assert query["redirect_uri"] == config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH
    assert query["resource"] == MCP_SERVER_URL


@respx.mock
async def test_credentials_choice_hides_client_metadata_without_my(
    hass: HomeAssistant, mock_mcp_client: Mock, credential: None
) -> None:
    """My Home Assistant must be loaded to offer the metadata client."""
    result = await _start_oauth_discovery(
        hass,
        mock_mcp_client,
        _oauth_server_metadata(client_id_metadata_document_supported=True),
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"
    assert result["menu_options"] == ["pick_implementation", "new_credentials"]


@respx.mock
async def test_credentials_choice_without_client_metadata(
    hass: HomeAssistant, mock_mcp_client: Mock, credential: None
) -> None:
    """The metadata client is only offered when the server supports it."""
    _enable_my_home_assistant(hass)
    result = await _start_oauth_discovery(
        hass, mock_mcp_client, _oauth_server_metadata()
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"
    assert result["menu_options"] == ["pick_implementation", "new_credentials"]


async def test_client_metadata_entry_reuses_the_published_client(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Token refresh for a metadata entry uses the same public client."""
    entry = _client_metadata_entry()
    entry.add_to_hass(hass)
    implementation = await async_get_config_entry_implementation(hass, entry)
    assert isinstance(implementation, McpClientMetadataImplementation)
    assert implementation.client_id == CIMD_CLIENT_ID
    assert implementation.client_secret == ""
    assert implementation.redirect_uri == config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH
    assert implementation.name == "Home Assistant"
    assert implementation.service_domain == DOMAIN

    aioclient_mock.post(
        OAUTH_TOKEN_URL,
        json={
            "access_token": "refreshed",
            "refresh_token": "next",
            "expires_in": 60,
        },
    )
    token = await implementation.async_refresh_token(
        {"access_token": "old", "refresh_token": "refresh", "expires_in": 1}
    )
    assert token["access_token"] == "refreshed"
    _method, _url, body, _headers = aioclient_mock.mock_calls[0]
    assert body["client_id"] == CIMD_CLIENT_ID
    assert body["resource"] == MCP_SERVER_URL
    assert body["grant_type"] == "refresh_token"
    assert "client_secret" not in body


@pytest.mark.parametrize(
    "client_id",
    [
        pytest.param("client_metadata", id="underscore_slug"),
        pytest.param("client-metadata", id="hyphen_slug"),
    ],
)
async def test_manual_credential_does_not_collide_with_client_metadata(
    hass: HomeAssistant, client_id: str
) -> None:
    """A manual client id that slugifies near the metadata id stays separate."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(client_id, "manual-secret"),
    )
    assert slugify(f"{DOMAIN}.{client_id}") == "mcp_client_metadata"
    assert CIMD_AUTH_IMPLEMENTATION != "mcp_client_metadata"

    entry = _client_metadata_entry()
    entry.add_to_hass(hass)
    implementation = await async_get_config_entry_implementation(hass, entry)
    assert isinstance(implementation, McpClientMetadataImplementation)
    assert implementation.client_id == CIMD_CLIENT_ID


@pytest.mark.parametrize(
    "client_id",
    [
        pytest.param("client_metadata", id="underscore_slug"),
        pytest.param("client-metadata", id="hyphen_slug"),
    ],
)
async def test_manual_entry_does_not_use_the_client_metadata_implementation(
    hass: HomeAssistant, client_id: str
) -> None:
    """A manual entry keeps its own client when the slug is close to the metadata id."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    implementation_id = slugify(f"{DOMAIN}.{client_id}")
    assert implementation_id == "mcp_client_metadata"
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(client_id, "manual-secret"),
        implementation_id,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": implementation_id,
            CONF_URL: MCP_SERVER_URL,
            CONF_AUTHORIZATION_URL: OAUTH_AUTHORIZE_URL,
            CONF_TOKEN_URL: OAUTH_TOKEN_URL,
        },
    )
    entry.add_to_hass(hass)
    implementation = await async_get_config_entry_implementation(hass, entry)
    assert not isinstance(implementation, McpClientMetadataImplementation)
    assert implementation is not None
    assert implementation.client_id == client_id


@pytest.mark.usefixtures("mock_setup_entry")
@respx.mock
async def test_reauth_client_metadata_entry_with_my(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Reauth for a metadata entry continues with the published client."""
    _enable_my_home_assistant(hass)
    config_entry = _client_metadata_entry()
    config_entry.add_to_hass(hass)

    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    query = URL(result["url"]).query
    assert query["client_id"] == CIMD_CLIENT_ID
    assert query["redirect_uri"] == config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH

    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES,
        client_id=CIMD_CLIENT_ID,
        redirect_uri=config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH,
    )
    _mcp_server_ready(mock_mcp_client)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["auth_implementation"] == CIMD_AUTH_IMPLEMENTATION
    assert config_entry.data[CONF_TOKEN]


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
@respx.mock
async def test_reauth_client_metadata_entry_without_my(
    hass: HomeAssistant,
    mock_mcp_client: Mock,
    credential: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Reauth uses saved endpoints when My Home Assistant is not loaded."""
    config_entry = _client_metadata_entry()
    config_entry.add_to_hass(hass)

    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"
    assert result["menu_options"] == ["pick_implementation", "new_credentials"]
    assert not respx.calls

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pick_implementation"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await perform_oauth_flow(
        hass,
        aioclient_mock,
        hass_client_no_auth,
        result,
        scopes=SCOPES,
    )
    _mcp_server_ready(mock_mcp_client)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["auth_implementation"] == AUTH_DOMAIN
    assert config_entry.data[CONF_TOKEN]


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
@respx.mock
async def test_reauth_client_metadata_entry_without_my_uses_auth_header(
    hass: HomeAssistant,
    credential: None,
) -> None:
    """Reauth still discovers from the WWW-Authenticate header when my is off."""
    config_entry = _client_metadata_entry()
    config_entry.add_to_hass(hass)

    auth_header = AuthenticateHeader(
        resource_metadata_url="https://example.com/custom-discovery",
        scopes=SCOPES,
    )
    config_entry.async_start_reauth(hass, data={"auth_header": auth_header})
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"

    respx.get("https://example.com/custom-discovery").mock(
        return_value=OAUTH_PROTECTED_RESOURCE_METADATA_RESPONSE
    )
    respx.get(OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT).mock(
        return_value=_oauth_server_metadata(client_id_metadata_document_supported=True)
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "credentials_choice"
    assert result["menu_options"] == ["pick_implementation", "new_credentials"]
    fetched = [str(call.request.url) for call in respx.calls]
    assert "https://example.com/custom-discovery" in fetched
    assert OAUTH_AUTHORIZATION_SERVER_DISCOVERY_ENDPOINT in fetched
    assert OAUTH_DISCOVERY_ENDPOINT not in fetched
