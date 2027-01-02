"""Tests for the webhook LLM tools."""

from unittest.mock import AsyncMock

from pytest_homeassistant.common import MockUser

from homeassistant.components import webhook
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LIST_WEBHOOKS_TOOL = "webhook__list_webhooks"


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str
) -> llm.APIInstance:
    """Set up the webhook integration and return an LLM API."""
    assert await async_setup_component(hass, webhook.DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != webhook.DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == webhook.DOMAIN]
    assert [tool.name for tool in tools] == [LIST_WEBHOOKS_TOOL]
    assert tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


async def test_list_webhooks(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the webhooks are listed in order and without their IDs."""
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    tool_result = await llm_api.async_call_tool(llm.ToolInput(LIST_WEBHOOKS_TOOL, {}))
    assert tool_result == llm.ToolResult(data={"webhooks": []})

    webhook.async_register(hass, "mobile_app", "Phone", "secret-id-1", AsyncMock())
    webhook.async_register(
        hass,
        "automation",
        "Open the gate",
        "secret-id-2",
        AsyncMock(),
        local_only=True,
        allowed_methods=["POST", "GET"],
    )
    webhook.async_register(hass, "mobile_app", "A tablet", "secret-id-3", AsyncMock())
    webhook.async_register(
        hass, "camera", "cam_secret-id-4", "cam_secret-id-4", AsyncMock()
    )

    tool_result = await llm_api.async_call_tool(llm.ToolInput(LIST_WEBHOOKS_TOOL, {}))

    assert tool_result == llm.ToolResult(
        data={
            "webhooks": [
                {
                    "domain": "automation",
                    "name": "Open the gate",
                    "local_only": True,
                    "allowed_methods": ["GET", "POST"],
                },
                {
                    "domain": "camera",
                    "name": None,
                    "local_only": False,
                    "allowed_methods": ["POST", "PUT"],
                },
                {
                    "domain": "mobile_app",
                    "name": "A tablet",
                    "local_only": False,
                    "allowed_methods": ["POST", "PUT"],
                },
                {
                    "domain": "mobile_app",
                    "name": "Phone",
                    "local_only": False,
                    "allowed_methods": ["POST", "PUT"],
                },
            ]
        }
    )
    assert "secret-id" not in str(tool_result.data)
