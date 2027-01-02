"""Tests for the intent_script LLM tools platform."""

from unittest.mock import patch

import pytest

from homeassistant.components import llm as llm_component
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.intent_script import llm as intent_script_llm
from homeassistant.components.intent_script.helpers import ScriptIntentHandler
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent, llm
from homeassistant.setup import async_setup_component

LIGHT_ENTITY_ID = "light.kitchen"


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and configure intent scripts."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(
        hass,
        "intent_script",
        {
            "intent_script": {
                "Tell a joke": {
                    "description": "Tell a joke",
                    "speech": {"text": "Why did the chicken cross the road?"},
                },
                "LightAction": {
                    "description": "Do a light thing",
                    "platforms": ["light"],
                    "speech": {"text": "Done"},
                },
                "Horoscope": {
                    "description": "Tell the horoscope of a zodiac sign",
                    "speech": {"text": "Good news for {{ ZodiacSign }}"},
                },
            }
        },
    )
    assert await async_setup_component(hass, "llm", {})
    hass.states.async_set(LIGHT_ENTITY_ID, "on", {"friendly_name": "Kitchen Light"})
    async_expose_entity(hass, "conversation", LIGHT_ENTITY_ID, True)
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


async def _tool_names(hass: HomeAssistant) -> set[str]:
    """Return the names of the tools offered by the intent_script platform."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    return {tool.name for tool in result.tools}


async def test_intent_scripts_exposed(hass: HomeAssistant) -> None:
    """Test intent scripts are exposed as LLM tools with slugified names."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tools = {tool.name: tool for tool in result.tools}
    # The user-provided "Tell a joke" name is slugified into a valid tool name.
    assert "intent_script__Tell_a_joke" in tools
    assert "intent_script__LightAction" in tools

    # The intents come from user configuration, so only the integration is known.
    assert tools["intent_script__Tell_a_joke"].integration == "intent_script"
    assert tools["intent_script__LightAction"].integration == "intent_script"


async def test_intent_script_tool_passes_custom_slots(hass: HomeAssistant) -> None:
    """Test an intent script tool passes a slot that its slot schema does not list."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tool = next(
        tool for tool in result.tools if tool.name == "intent_script__Horoscope"
    )

    tool_result = await tool.async_call(
        hass, llm.ToolInput(tool.name, {"ZodiacSign": "virgo"}), _llm_context()
    )

    assert tool_result.data["speech"]["plain"]["speech"] == "Good news for virgo"


async def test_intent_script_platform_filtered(hass: HomeAssistant) -> None:
    """Test a platform-restricted intent script requires an exposed entity."""
    async_expose_entity(hass, "conversation", LIGHT_ENTITY_ID, False)
    names = await _tool_names(hass)
    assert "intent_script__LightAction" not in names
    # Unrestricted intent scripts stay exposed.
    assert "intent_script__Tell_a_joke" in names


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert intent_script_llm.async_get_tools(hass, _llm_context(), "other") is None


async def test_no_tools_when_no_scripts_match(hass: HomeAssistant) -> None:
    """Test None is returned when no intent scripts match the exposed domains."""
    async_expose_entity(hass, "conversation", LIGHT_ENTITY_ID, False)
    restricted_handlers = [
        handler
        for handler in intent.async_get(hass)
        if isinstance(handler, ScriptIntentHandler) and handler.platforms
    ]
    with patch(
        "homeassistant.components.intent_script.llm.intent.async_get",
        return_value=restricted_handlers,
    ):
        assert intent_script_llm.async_get_tools(hass, _llm_context(), "assist") is None
