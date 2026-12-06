"""Tests for the todo LLM tools platform."""

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components import llm as llm_component, todo
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.todo import llm as todo_llm
from homeassistant.components.todo.services import TODO_SERVICE_GET_ITEMS_SCHEMA
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import config_validation as cv, llm
from homeassistant.setup import async_setup_component

ENTITY_ID = "todo.test_list"


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and expose a to-do list."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, "todo", {})
    assert await async_setup_component(hass, "llm", {})
    hass.states.async_set(ENTITY_ID, "0", {"friendly_name": "Mock Todo List Name"})
    async_expose_entity(hass, "conversation", ENTITY_ID, True)
    await hass.async_block_till_done()


def _llm_context() -> llm.LLMContext:
    """Return an LLM context for the conversation assistant."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="*",
        assistant="conversation",
        device_id=None,
    )


async def test_get_tools_no_exposed_todo(hass: HomeAssistant) -> None:
    """Test no todo tool is offered when no to-do list is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert "todo__get_items" not in [tool.name for tool in result.tools]
    assert result.prompt is None or todo_llm.TODO_LLM_PROMPT not in result.prompt
    assert todo_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert todo_llm.async_get_tools(hass, _llm_context(), "other") is None


async def test_todo_get_items_tool(hass: HomeAssistant) -> None:
    """Test the todo get items tool is exposed and works via the platform."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    assert result.prompt is not None
    assert todo_llm.TODO_LLM_PROMPT in result.prompt
    tool = next((tool for tool in result.tools if tool.name == "todo__get_items"), None)
    assert tool is not None
    assert tool.parameters.schema["todo_list"].container == ["Mock Todo List Name"]
    assert tool.title == "Get to-do list items"
    assert tool.integration == todo.DOMAIN
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    calls = async_mock_service(
        hass,
        domain=todo.DOMAIN,
        service=todo.TodoServices.GET_ITEMS,
        schema=cv.make_entity_service_schema(TODO_SERVICE_GET_ITEMS_SCHEMA),
        response={
            ENTITY_ID: {
                "items": [
                    {"uid": "1234", "summary": "Buy milk", "status": "needs_action"},
                ]
            }
        },
    )

    result = await tool.async_call(
        hass,
        llm.ToolInput("todo__get_items", {"todo_list": "Mock Todo List Name"}),
        llm_context,
    )

    assert len(calls) == 1
    assert calls[0].data == {"entity_id": [ENTITY_ID], "status": ["needs_action"]}
    assert result == llm.ToolResult(
        data={
            "items": [{"uid": "1234", "status": "needs_action", "summary": "Buy milk"}]
        }
    )


@pytest.mark.parametrize(
    ("status", "expected_data"),
    [
        # "all" is sent without a status filter, so the service returns every item.
        ("all", {"entity_id": [ENTITY_ID]}),
        ("needs_action", {"entity_id": [ENTITY_ID], "status": ["needs_action"]}),
        ("completed", {"entity_id": [ENTITY_ID], "status": ["completed"]}),
    ],
)
async def test_todo_get_items_status_filter(
    hass: HomeAssistant, status: str, expected_data: dict[str, list[str]]
) -> None:
    """Test the status filter is translated into the service call."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(tool for tool in result.tools if tool.name == "todo__get_items")

    calls = async_mock_service(
        hass,
        domain=todo.DOMAIN,
        service=todo.TodoServices.GET_ITEMS,
        schema=cv.make_entity_service_schema(TODO_SERVICE_GET_ITEMS_SCHEMA),
        response={ENTITY_ID: {"items": []}},
    )
    await tool.async_call(
        hass,
        llm.ToolInput(
            "todo__get_items", {"todo_list": "Mock Todo List Name", "status": status}
        ),
        llm_context,
    )
    assert calls[0].data == expected_data


async def test_todo_list_intents_exposed(hass: HomeAssistant) -> None:
    """Test the todo list intents are exposed as tools when a list is exposed."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tools = {tool.name: tool for tool in result.tools}
    assert "todo__HassListAddItem" in tools
    assert "todo__HassListCompleteItem" in tools
    assert "todo__HassListRemoveItem" in tools

    # Completing or removing an item raises on a repeat, so neither is
    # idempotent. Adding an item takes nothing away.
    assert {
        name: (tool.title, tool.integration, tool.annotations)
        for name, tool in tools.items()
        if name.startswith("todo__HassList")
    } == {
        "todo__HassListAddItem": (
            "Add to-do list item",
            todo.DOMAIN,
            llm.ToolAnnotations(destructive=False, open_world=False),
        ),
        "todo__HassListCompleteItem": (
            "Complete to-do list item",
            todo.DOMAIN,
            llm.ToolAnnotations(open_world=False),
        ),
        "todo__HassListRemoveItem": (
            "Remove to-do list item",
            todo.DOMAIN,
            llm.ToolAnnotations(open_world=False),
        ),
    }
