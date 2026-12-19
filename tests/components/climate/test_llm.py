"""Tests for the climate LLM tools platform."""

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components import llm as llm_component
from homeassistant.components.climate import (
    DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
    llm as climate_llm,
)
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

ENTITY_ID = "climate.test"


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and expose a climate entity."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, "climate", {})
    assert await async_setup_component(hass, "llm", {})
    hass.states.async_set(
        ENTITY_ID,
        "on",
        {
            "friendly_name": "Test climate",
            "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.OFF, HVACMode.HEAT],
            ClimateEntityCapabilityAttribute.FAN_MODES: ["auto", "Low", "Turbo"],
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


async def _tool_names(hass: HomeAssistant) -> set[str]:
    """Return the names of the tools offered by the climate platform."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    return {tool.name for tool in result.tools}


@pytest.mark.parametrize(
    ("tool_name", "title"),
    [
        ("climate__HassClimateSetTemperature", "Set temperature"),
        ("climate__HassClimateSetFanMode", "Set fan mode"),
        ("climate__HassClimateSetHvacMode", "Set HVAC mode"),
    ],
)
async def test_intent_tool_exposed(
    hass: HomeAssistant, tool_name: str, title: str
) -> None:
    """Test the intent tools are offered for an exposed climate entity."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tools = {tool.name: tool for tool in result.tools}
    assert tool_name in tools

    tool = tools[tool_name]
    assert tool.title == title
    assert tool.integration == DOMAIN
    assert tool.annotations == llm.ToolAnnotations(idempotent=True, open_world=False)


@pytest.mark.parametrize(
    ("tool_name", "service", "service_data"),
    [
        pytest.param(
            "climate__HassClimateSetTemperature",
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 25},
            id="temperature",
        ),
        pytest.param(
            "climate__HassClimateSetHvacMode",
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            id="hvac_mode",
        ),
    ],
)
@pytest.mark.parametrize(
    "target_args",
    [
        pytest.param(
            {"area": "", "floor": "", "name": "Test climate"},
            id="named-target",
        ),
        pytest.param(
            {"area": "", "floor": " ", "name": None},
            id="implicit-single-target",
        ),
    ],
)
async def test_intent_omits_empty_optional_targets(
    hass: HomeAssistant,
    target_args: dict[str, str | None],
    tool_name: str,
    service: ClimateService,
    service_data: dict[str, str | int],
) -> None:
    """Test empty optional targets do not invalidate a climate LLM tool call."""
    api = await llm.async_get_api(hass, "assist", _llm_context())
    calls = async_mock_service(hass, DOMAIN, service)

    response = await api.async_call_tool(
        llm.ToolInput(
            tool_name,
            {**target_args, **service_data},
        )
    )

    assert len(calls) == 1
    assert calls[0].data == {
        "entity_id": ENTITY_ID,
        **service_data,
    }
    assert response.data["response_type"] == "action_done"


async def test_set_fan_mode(hass: HomeAssistant) -> None:
    """Test the fan mode tool resolves the mode against the entity's fan modes."""
    api = await llm.async_get_api(hass, "assist", _llm_context())
    calls = async_mock_service(hass, DOMAIN, ClimateService.SET_FAN_MODE)

    response = await api.async_call_tool(
        llm.ToolInput(
            "climate__HassClimateSetFanMode",
            {"name": "Test climate", "fan_mode": "low"},
        )
    )

    assert len(calls) == 1
    assert calls[0].data == {
        "entity_id": ENTITY_ID,
        ClimateServiceArgument.FAN_MODE: "Low",
    }
    assert response.data["response_type"] == "action_done"


async def test_intent_tool_not_exposed(hass: HomeAssistant) -> None:
    """Test the intent tools are hidden when no climate entity is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    tool_names = await _tool_names(hass)
    assert "climate__HassClimateSetTemperature" not in tool_names
    assert "climate__HassClimateSetFanMode" not in tool_names
    assert "climate__HassClimateSetHvacMode" not in tool_names
    assert climate_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert climate_llm.async_get_tools(hass, _llm_context(), "other") is None
