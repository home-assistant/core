"""Tests for the config LLM tools that manage helpers."""

import probatio
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.config.llm import async_get_tools
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType

HELPER_TOOLS = [
    "config__get_helper",
    "config__create_helper",
    "config__update_helper",
    "config__delete_helper",
]


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test",
        context=None,
        language="en",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
async def tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> dict[str, llm.Tool]:
    """Set up helper domains and return the helper tools by name."""
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"yaml_toggle": {"name": "YAML"}}}
    )
    assert await async_setup_component(hass, "counter", {})
    assert await async_setup_component(hass, "schedule", {})
    llm_tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    return {tool.name: tool for tool in llm_tools.tools if tool.name in HELPER_TOOLS}


async def _call(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tool: llm.Tool,
    tool_args: JsonObjectType,
) -> JsonObjectType:
    """Call a tool and return its result."""
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, tool_args), llm_context
    )
    return result.data["result"]


async def test_async_get_tools(hass: HomeAssistant, tools: dict[str, llm.Tool]) -> None:
    """Test the helper tools are returned when helper domains are set up."""
    assert list(tools) == HELPER_TOOLS


def test_parameters_openapi(
    tools: dict[str, llm.Tool], snapshot: SnapshotAssertion
) -> None:
    """Test that the tool schemas can be exported for LLM clients."""
    assert {
        name: probatio.to_openapi(tool.parameters) for name, tool in tools.items()
    } == snapshot


def test_annotations(tools: dict[str, llm.Tool], snapshot: SnapshotAssertion) -> None:
    """Test the annotations of the helper tools."""
    assert {name: tool.annotations for name, tool in tools.items()} == snapshot


async def test_get_helper_fields(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tools: dict[str, llm.Tool],
    snapshot: SnapshotAssertion,
) -> None:
    """Test getting the fields of a helper domain."""
    result = await _call(
        hass, llm_context, tools["config__get_helper"], {"domain": "counter"}
    )
    assert result == snapshot


async def test_create_update_delete_helper(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    llm_context: llm.LLMContext,
    tools: dict[str, llm.Tool],
) -> None:
    """Test the life cycle of a helper."""
    result = await _call(
        hass,
        llm_context,
        tools["config__create_helper"],
        {
            "domain": "input_boolean",
            "config": {"name": "Guest mode", "icon": "mdi:account"},
        },
    )
    assert result == {
        "entity_id": "input_boolean.guest_mode",
        "config": {"name": "Guest mode", "icon": "mdi:account"},
    }
    state = hass.states.get("input_boolean.guest_mode")
    assert state is not None
    assert state.attributes["icon"] == "mdi:account"

    result = await _call(
        hass,
        llm_context,
        tools["config__update_helper"],
        {
            "entity_id": "input_boolean.guest_mode",
            "changes": {"icon": None, "initial": True},
        },
    )
    assert result == {
        "entity_id": "input_boolean.guest_mode",
        "config": {"name": "Guest mode", "initial": True},
    }
    await hass.async_block_till_done()
    state = hass.states.get("input_boolean.guest_mode")
    assert state is not None
    assert "icon" not in state.attributes

    result = await _call(
        hass,
        llm_context,
        tools["config__get_helper"],
        {"entity_id": "input_boolean.guest_mode"},
    )
    assert result["domain"] == "input_boolean"
    assert result["config"] == {"name": "Guest mode", "initial": True}
    assert set(result["fields"]["properties"]) == {"name", "initial", "icon"}

    result = await _call(
        hass,
        llm_context,
        tools["config__delete_helper"],
        {"entity_id": "input_boolean.guest_mode"},
    )
    assert result == {"entity_id": "input_boolean.guest_mode"}
    await hass.async_block_till_done()
    assert hass.states.get("input_boolean.guest_mode") is None
    assert entity_registry.async_get("input_boolean.guest_mode") is None


async def test_create_helper_normalizes_config(
    hass: HomeAssistant, llm_context: llm.LLMContext, tools: dict[str, llm.Tool]
) -> None:
    """Test the config is normalized like in the websocket API."""
    result = await _call(
        hass,
        llm_context,
        tools["config__create_helper"],
        {
            "domain": "schedule",
            "config": {"name": "Work", "monday": [{"from": "07:00", "to": "16:00"}]},
        },
    )
    assert result["entity_id"] == "schedule.work"
    assert result["config"]["monday"] == [{"from": "07:00:00", "to": "16:00:00"}]


@pytest.mark.parametrize(
    ("tool_name", "tool_args", "error"),
    [
        pytest.param(
            "config__create_helper",
            {"domain": "counter", "config": {"name": "Visitors", "step": "x"}},
            "expected int at 'step'. Got 'x'",
            id="create_invalid",
        ),
        pytest.param(
            "config__update_helper",
            {"entity_id": "input_boolean.yaml_toggle", "changes": {}},
            "Helper 'input_boolean.yaml_toggle' is defined in YAML",
            id="update_yaml",
        ),
        pytest.param(
            "config__delete_helper",
            {"entity_id": "sensor.unknown"},
            "Entity 'sensor.unknown' is not a helper",
            id="delete_unknown",
        ),
        pytest.param(
            "config__get_helper",
            {},
            "Give an entity_id or a domain",
            id="get_without_arguments",
        ),
        pytest.param(
            "config__get_helper",
            {"entity_id": "input_boolean.yaml_toggle", "domain": "counter"},
            "Give an entity_id or a domain, not both",
            id="get_with_both_arguments",
        ),
    ],
)
async def test_helper_tool_errors(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tools: dict[str, llm.Tool],
    tool_name: str,
    tool_args: JsonObjectType,
    error: str,
) -> None:
    """Test errors of the helper tools."""
    with pytest.raises(HomeAssistantError, match=error):
        await _call(hass, llm_context, tools[tool_name], tool_args)


async def test_update_helper_invalid(
    hass: HomeAssistant, llm_context: llm.LLMContext, tools: dict[str, llm.Tool]
) -> None:
    """Test an update that makes the config invalid changes nothing."""
    await _call(
        hass,
        llm_context,
        tools["config__create_helper"],
        {"domain": "counter", "config": {"name": "Visitors"}},
    )

    with pytest.raises(HomeAssistantError, match="expected int"):
        await _call(
            hass,
            llm_context,
            tools["config__update_helper"],
            {"entity_id": "counter.visitors", "changes": {"step": "x"}},
        )

    result = await _call(
        hass,
        llm_context,
        tools["config__get_helper"],
        {"entity_id": "counter.visitors"},
    )
    assert result["config"]["step"] == 1


async def test_update_helper_unknown_field(
    hass: HomeAssistant, llm_context: llm.LLMContext, tools: dict[str, llm.Tool]
) -> None:
    """Test an update with a misspelled field changes nothing."""
    await _call(
        hass,
        llm_context,
        tools["config__create_helper"],
        {"domain": "counter", "config": {"name": "Visitors", "icon": "mdi:account"}},
    )

    with pytest.raises(HomeAssistantError, match="Unknown fields: icn"):
        await _call(
            hass,
            llm_context,
            tools["config__update_helper"],
            {"entity_id": "counter.visitors", "changes": {"icn": None}},
        )

    result = await _call(
        hass,
        llm_context,
        tools["config__get_helper"],
        {"entity_id": "counter.visitors"},
    )
    assert result["config"]["icon"] == "mdi:account"


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({"domain": "light", "config": {}}, id="not_a_helper_domain"),
        pytest.param(
            {"domain": "counter", "config": "name"}, id="config_not_an_object"
        ),
    ],
)
def test_create_helper_invalid_arguments(
    tools: dict[str, llm.Tool], tool_args: JsonObjectType
) -> None:
    """Test the create tool rejects invalid arguments."""
    with pytest.raises(probatio.Invalid):
        tools["config__create_helper"].parameters(tool_args)
