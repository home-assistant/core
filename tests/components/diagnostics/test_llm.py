"""Tests for the diagnostics LLM tools."""

from datetime import timedelta
from http import HTTPStatus
from unittest.mock import AsyncMock, Mock

from aiohttp.test_utils import make_mocked_request
from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser, mock_platform
from pytest_homeassistant.typing import ClientSessionGenerator
from yarl import URL

from homeassistant.components import http, websocket_api
from homeassistant.components.diagnostics import DOMAIN
from homeassistant.components.diagnostics.llm import async_get_tools
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "diagnostics__get_config_entry_diagnostics"
EXTERNAL_URL = "https://example.com"
ENTRY_ID = "01J000000000000000000A8K2M"
SHORT_ID = "fake_integration:8K2M"


@pytest.fixture
def llm_context(hass_admin_user: MockUser) -> llm.LLMContext:
    """Return an LLM context of an admin user."""
    return llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="en",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
def handler() -> AsyncMock:
    """Return the diagnostics handler."""
    return AsyncMock(return_value={"devices": [{"name": "Lamp"}]})


@pytest.fixture
async def api(
    hass: HomeAssistant, handler: AsyncMock, llm_context: llm.LLMContext
) -> llm.APIInstance:
    """Set up the diagnostics and config tools."""
    hass.config.external_url = EXTERNAL_URL
    hass.config.components.add("fake_integration")
    mock_platform(
        hass,
        "fake_integration.diagnostics",
        Mock(
            spec=["async_get_config_entry_diagnostics"],
            async_get_config_entry_diagnostics=handler,
        ),
    )
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "config", {})
    assert await async_setup_component(hass, "llm", {})
    MockConfigEntry(domain="fake_integration", entry_id=ENTRY_ID).add_to_hass(hass)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Only expose the download tool on the Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None
    tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert tools is not None
    assert [tool.name for tool in tools.tools] == [TOOL_NAME]
    assert list(tools.tools[0].parameters.schema) == ["entry_id"]


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_download(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    hass_access_token: str,
    api: llm.APIInstance,
    handler: AsyncMock,
) -> None:
    """Pass an ID from the config tool and download without an auth header."""
    entries = await api.async_call_tool(
        llm.ToolInput("config__get_config_entries", {"domain": "fake_integration"})
    )
    entry_id = entries.data["result"][0]["entry_id"]
    assert entry_id == SHORT_ID
    request = make_mocked_request("GET", "/")
    request[http.KEY_HASS_REFRESH_TOKEN_ID] = hass.auth.async_validate_access_token(
        hass_access_token
    ).id
    with http.current_request.set(request):
        result = await api.async_call_tool(
            llm.ToolInput(TOOL_NAME, {"entry_id": entry_id})
        )

    handler.assert_not_called()
    assert not result.error
    assert list(result.data) == ["download_url"]
    url = URL(result.data["download_url"])
    assert str(url.origin()) == EXTERNAL_URL
    assert url.path == f"/api/diagnostics/config_entry/{ENTRY_ID}"
    client = await hass_client_no_auth()
    response = await client.get(url.relative())
    assert response.status == HTTPStatus.OK
    assert (await response.json())["data"] == handler.return_value
    handler.assert_awaited_once()
    with freeze_time(timedelta(minutes=11)):
        response = await client.get(url.relative())
        assert response.status == HTTPStatus.UNAUTHORIZED


async def test_websocket(
    hass: HomeAssistant, hass_access_token: str, api: llm.APIInstance
) -> None:
    """Sign with the WebSocket session."""
    token = hass.auth.async_validate_access_token(hass_access_token)
    with websocket_api.current_connection.set(Mock(refresh_token_id=token.id)):
        result = await api.async_call_tool(
            llm.ToolInput(TOOL_NAME, {"entry_id": SHORT_ID})
        )
    assert result.data["download_url"].startswith(
        f"{EXTERNAL_URL}/api/diagnostics/config_entry/{ENTRY_ID}?authSig="
    )


async def test_no_session(api: llm.APIInstance) -> None:
    """The content user cannot download diagnostics."""
    with pytest.raises(HomeAssistantError, match="active administrator session"):
        await api.async_call_tool(llm.ToolInput(TOOL_NAME, {"entry_id": SHORT_ID}))


async def test_wrong_session(
    hass: HomeAssistant, hass_read_only_access_token: str, api: llm.APIInstance
) -> None:
    """Do not sign with a different user's session."""
    token = hass.auth.async_validate_access_token(hass_read_only_access_token)
    with (
        websocket_api.current_connection.set(Mock(refresh_token_id=token.id)),
        pytest.raises(HomeAssistantError, match="active administrator session"),
    ):
        await api.async_call_tool(llm.ToolInput(TOOL_NAME, {"entry_id": SHORT_ID}))


@pytest.mark.parametrize("external_url", [None, "http://example.com"])
async def test_no_external_https_url(
    hass: HomeAssistant, api: llm.APIInstance, external_url: str | None
) -> None:
    """Do not fall back to an internal or insecure URL."""
    hass.config.internal_url = "https://internal.example.com"
    hass.config.external_url = external_url
    with pytest.raises(HomeAssistantError, match="external HTTPS URL"):
        await api.async_call_tool(llm.ToolInput(TOOL_NAME, {"entry_id": SHORT_ID}))


async def test_unknown_entry(api: llm.APIInstance) -> None:
    """Reject missing entries."""
    with pytest.raises(HomeAssistantError, match="not found"):
        await api.async_call_tool(llm.ToolInput(TOOL_NAME, {"entry_id": "test:1234"}))


async def test_no_diagnostics(hass: HomeAssistant, api: llm.APIInstance) -> None:
    """Reject integrations without config entry diagnostics."""
    MockConfigEntry(domain="test", entry_id="01J000000000000000000B8K2M").add_to_hass(
        hass
    )
    with pytest.raises(HomeAssistantError, match="no config entry diagnostics"):
        await api.async_call_tool(llm.ToolInput(TOOL_NAME, {"entry_id": "test:8K2M"}))
