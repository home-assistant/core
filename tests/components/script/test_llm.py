"""Tests for the script LLM tools platform."""

import json
from pathlib import Path
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser

from homeassistant.components import llm as llm_component
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.script import llm as script_llm
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    category_registry as cr,
    entity_registry as er,
    label_registry as lr,
    llm,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util
from homeassistant.util.json import JsonObjectType

ENTITY_ID = "script.test_script"


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and expose a script."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, "llm", {})
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "test_script": {
                    "alias": "test script",
                    "description": "This is a test script",
                    "sequence": [
                        {"variables": {"result": {"drinks": 2}}},
                        {"stop": True, "response_variable": "result"},
                    ],
                    "fields": {
                        "beer": {"description": "Number of beers", "required": True},
                    },
                },
                "unexposed_script": {"sequence": []},
                "123456": {"description": 0, "sequence": []},
            }
        },
    )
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


async def test_script_tool_title(hass: HomeAssistant) -> None:
    """Test the script tool is titled with the name the user gave the script."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tool = next(tool for tool in result.tools if tool.name == "script__test_script")
    assert tool.title == "test script"
    assert tool.integration == "script"


async def test_script_tool_only_exposed(hass: HomeAssistant) -> None:
    """Test only exposed scripts get a tool."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    names = [tool.name for tool in result.tools]
    assert "script__test_script" in names
    assert "unexposed_script" not in names


async def test_script_tool_not_exposed(hass: HomeAssistant) -> None:
    """Test no script tool is offered when the script is not exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert "script__test_script" not in [tool.name for tool in result.tools]
    assert script_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert script_llm.async_get_tools(hass, _llm_context(), "other") is None


async def test_script_tool_call(hass: HomeAssistant) -> None:
    """Test calling the exposed script through its tool."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(tool for tool in result.tools if tool.name == "script__test_script")

    response = await tool.async_call(
        hass, llm.ToolInput("script__test_script", {"beer": 1}), llm_context
    )
    assert response == llm.ToolResult(data={"result": {"drinks": 2}})


async def test_script_tool_name_not_started_with_digit(hass: HomeAssistant) -> None:
    """Test a script whose id starts with a digit gets a valid tool name."""
    async_expose_entity(hass, "conversation", "script.123456", True)
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert "script__123456" in [tool.name for tool in result.tools]


async def test_script_tool_description_includes_aliases(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the script tool description is extended with the entity aliases."""
    entity_registry.async_update_entity(ENTITY_ID, aliases=["barkeep", "pour a drink"])
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tool = next(tool for tool in result.tools if tool.name == "script__test_script")
    assert tool.description == (
        "This is a test script. Aliases: ['barkeep', 'pour a drink']"
    )


def _list_scripts_expected(last_triggered: str | None) -> list[JsonObjectType]:
    """Return the listed scripts of the fixture, sorted by name."""
    return [
        {
            "entity_id": "script.123456",
            "name": "123456",
            "state": "off",
            "last_triggered": None,
            "description": "0",
        },
        {
            "entity_id": ENTITY_ID,
            "name": "test script",
            "state": "off",
            "last_triggered": last_triggered,
            "description": "This is a test script",
        },
        {
            "entity_id": "script.unexposed_script",
            "name": "unexposed_script",
            "state": "off",
            "last_triggered": None,
        },
    ]


async def _list_scripts(
    hass: HomeAssistant, tool_args: JsonObjectType
) -> JsonObjectType:
    """Call the list scripts tool and return its result."""
    tool = script_llm.ListScriptsTool()
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, tool_args), _llm_context()
    )
    assert result.error is False
    return result.data


async def test_home_assistant_api_tools(hass: HomeAssistant) -> None:
    """Test the Home Assistant API gets the list tool, not the script tools."""
    tools = script_llm.async_get_tools(hass, _llm_context(), llm.LLM_API_HOME_ASSISTANT)
    assert tools is not None
    assert [tool.name for tool in tools.tools] == [
        "script__list_scripts",
        "script__get_config",
        "script__create_script",
        "script__update_script",
        "script__delete_script",
    ]


@pytest.mark.freeze_time("2026-11-24 12:00:00+00:00")
async def test_list_scripts(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    category_registry: cr.CategoryRegistry,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test listing the scripts sorted by name, with their area, category and labels."""
    entity_registry.async_update_entity(
        ENTITY_ID,
        area_id=area_registry.async_create("Kitchen").id,
        categories={
            "script": category_registry.async_create(
                scope="script", name="Drinks"
            ).category_id
        },
        labels={
            label_registry.async_create(name).label_id for name in ("Party", "Bar")
        },
    )
    await hass.services.async_call(
        "script", "turn_on", {"entity_id": ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()

    expected = _list_scripts_expected("2026-11-24T12:00:00+00:00")
    expected[1] |= {
        "area": "Kitchen",
        "category": "Drinks",
        "labels": ["Bar", "Party"],
    }
    assert await _list_scripts(hass, {}) == {"scripts": expected, "total": 3}


async def test_list_scripts_pages(hass: HomeAssistant) -> None:
    """Test the next_offset points to the next page."""
    with patch("homeassistant.components.script.llm._LIMIT", 2):
        first = await _list_scripts(hass, {})
        second = await _list_scripts(hass, {"offset": first["next_offset"]})

    assert first == {
        "scripts": _list_scripts_expected(None)[:2],
        "total": 3,
        "next_offset": 2,
    }
    assert second == {"scripts": _list_scripts_expected(None)[2:], "total": 3}


@pytest.mark.parametrize("offset", [-1, "first"])
async def test_list_scripts_invalid_offset(hass: HomeAssistant, offset: object) -> None:
    """Test an invalid offset is rejected by the schema."""
    tool = script_llm.ListScriptsTool()
    with pytest.raises(probatio.Invalid):
        await tool.async_call(
            hass, llm.ToolInput(tool.name, {"offset": offset}), _llm_context()
        )


async def test_get_config(hass: HomeAssistant) -> None:
    """Test getting the configuration of a script."""
    tool = script_llm.GetConfigTool()
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, {"entity_id": ENTITY_ID}), _llm_context()
    )

    assert result.data["entity_id"] == ENTITY_ID
    assert result.data["config"] == {
        "alias": "test script",
        "description": "This is a test script",
        "sequence": [
            {"variables": {"result": {"drinks": 2}}},
            {"stop": True, "response_variable": "result"},
        ],
        "fields": {"beer": {"description": "Number of beers", "required": True}},
    }


@pytest.mark.parametrize(
    ("entity_id", "error"),
    [
        ("script.unknown", HomeAssistantError),
        ("automation.test_script", probatio.Invalid),
    ],
)
async def test_get_config_not_found(
    hass: HomeAssistant, entity_id: str, error: type[Exception]
) -> None:
    """Test an unknown script or another domain is rejected."""
    tool = script_llm.GetConfigTool()
    with pytest.raises(error):
        await tool.async_call(
            hass, llm.ToolInput(tool.name, {"entity_id": entity_id}), _llm_context()
        )


async def test_get_config_of_blueprint_script(hass: HomeAssistant) -> None:
    """Test a script made from a blueprint returns the blueprint and its inputs."""
    use_blueprint = {
        "path": "test_service.yaml",
        "input": {"service_to_call": "test.script"},
    }
    with patch(
        "homeassistant.config.load_yaml_config_file",
        return_value={"script": {"from_blueprint": {"use_blueprint": use_blueprint}}},
    ):
        await hass.services.async_call("script", "reload", blocking=True)

    tool = script_llm.GetConfigTool()
    result = await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {"entity_id": "script.from_blueprint"}),
        _llm_context(),
    )

    assert hass.states.get("script.from_blueprint").state == "off"
    assert result.data["config"] == {"use_blueprint": use_blueprint}


async def test_script_id_schema() -> None:
    """Providers must see a string schema for the optional script ID."""
    schema = probatio.to_openapi(script_llm.CreateScriptTool.parameters)
    assert schema["properties"]["script_id"]["type"] == "string"


async def test_edit_script(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
) -> None:
    """Edit through the API and reject an update based on a stale read."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text("script: !include scripts.yaml\n")
    path = tmp_path / "scripts.yaml"
    llm_context = _llm_context()
    llm_context.context = Context(user_id=hass_admin_user.id)
    api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)
    with pytest.raises(HomeAssistantError):
        await api.async_call_tool(
            llm.ToolInput(
                "script__create_script", {"config": json.dumps({"alias": "Invalid"})}
            )
        )
    with pytest.raises(HomeAssistantError, match="alias or provide script_id"):
        await api.async_call_tool(
            llm.ToolInput(
                "script__create_script", {"config": json.dumps({"sequence": []})}
            )
        )
    with pytest.raises(HomeAssistantError, match="already in use"):
        await api.async_call_tool(
            llm.ToolInput(
                "script__create_script",
                {"config": json.dumps({"sequence": []}), "script_id": "turn_on"},
            )
        )
    with pytest.raises(probatio.Invalid):
        await api.async_call_tool(
            llm.ToolInput(
                "script__create_script",
                {"config": json.dumps({"sequence": []}), "script_id": ""},
            )
        )
    assert not path.exists()

    config = {"alias": "Moon", "sequence": []}
    created = await api.async_call_tool(
        llm.ToolInput("script__create_script", {"config": json.dumps(config)})
    )
    assert created.data["entity_id"] == "script.moon"
    assert hass.states.get("script.moon") is not None

    with pytest.raises(HomeAssistantError, match="already in use"):
        await api.async_call_tool(
            llm.ToolInput("script__create_script", {"config": json.dumps(config)})
        )

    entity_registry.async_update_entity("script.moon", new_entity_id="script.evening")
    await hass.async_block_till_done()
    target = {"entity_id": "script.evening"}
    read = await api.async_call_tool(llm.ToolInput("script__get_config", target))
    assert read.data["config"] == config
    assert isinstance(read.data["config_version"], str)
    assert len(read.data["config_version"]) == 12

    original = path.read_text()
    for invalid in ("moon: []", "- moon"):
        path.write_text(invalid)
        fallback = await api.async_call_tool(
            llm.ToolInput("script__get_config", target)
        )
        assert fallback.data["config"] == config
        assert "config_version" not in fallback.data
    path.write_text(original)

    updated = {**config, "description": "Changed"}
    revision = {**target, "config_version": read.data["config_version"]}
    with pytest.raises(probatio.Invalid, match="config_version"):
        await api.async_call_tool(
            llm.ToolInput(
                "script__update_script", {**target, "config": json.dumps(updated)}
            )
        )
    with pytest.raises(probatio.Invalid, match="config_version"):
        await api.async_call_tool(llm.ToolInput("script__delete_script", target))

    await api.async_call_tool(
        llm.ToolInput(
            "script__update_script", {**revision, "config": json.dumps(updated)}
        )
    )
    with pytest.raises(HomeAssistantError, match="changed"):
        await api.async_call_tool(
            llm.ToolInput(
                "script__update_script", {**revision, "config": json.dumps(config)}
            )
        )
    with pytest.raises(HomeAssistantError, match="changed"):
        await api.async_call_tool(llm.ToolInput("script__delete_script", revision))
    assert yaml_util.parse_yaml(path.read_text()) == {"moon": updated}
    current = await api.async_call_tool(llm.ToolInput("script__get_config", target))
    assert current.data["config"] == updated
    assert current.data["config_version"] != read.data["config_version"]

    deleted = await api.async_call_tool(
        llm.ToolInput(
            "script__delete_script",
            {**target, "config_version": current.data["config_version"]},
        )
    )
    assert deleted.data["deleted_config"] == updated
    assert deleted.data["script_id"] == created.data["script_id"]
    assert entity_registry.async_get("script.evening") is None
    assert yaml_util.parse_yaml(path.read_text()) == {}
    await hass.async_block_till_done()
    assert not hass.services.has_service("script", "moon")
    assert hass.states.get("script.evening") is None
    recreated = await api.async_call_tool(
        llm.ToolInput(
            "script__create_script",
            {
                "script_id": deleted.data["script_id"],
                "config": json.dumps(deleted.data["deleted_config"]),
            },
        )
    )
    assert recreated.data["entity_id"] == "script.evening"
