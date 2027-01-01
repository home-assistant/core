"""Tests for the persistent notification LLM tools."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import persistent_notification as pn
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "persistent_notification__get_notifications"


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test",
        context=None,
        language="*",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
async def llm_api(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> llm.APIInstance:
    """Set up the integration and return the Home Assistant LLM API."""
    assert await async_setup_component(hass, pn.DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


async def test_tool_exposure_and_schema(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, llm_context)
    assert all(tool.integration != pn.DOMAIN for tool in assist_api.tools)

    tools = [tool for tool in llm_api.tools if tool.integration == pn.DOMAIN]
    assert {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


async def test_get_notifications(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the notifications are returned newest first, without dismissed ones."""
    freezer.move_to("2026-12-29T10:00:00+00:00")
    pn.async_create(hass, "Old message", notification_id="old")
    freezer.tick(timedelta(minutes=5))
    pn.async_create(hass, "Dismissed message", notification_id="dismissed")
    freezer.tick(timedelta(minutes=5))
    pn.async_create(hass, "New message", title="New", notification_id="new")
    pn.async_dismiss(hass, "dismissed")

    result = await llm_api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))

    assert not result.error
    assert result.data == snapshot


async def test_get_no_notifications(llm_api: llm.APIInstance) -> None:
    """Test the result without notifications."""
    result = await llm_api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))

    assert not result.error
    assert result.data == {"notifications": []}
