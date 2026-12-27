"""Tests for the logger LLM tools."""

import logging

import probatio
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.logger import DOMAIN
from homeassistant.components.logger.helpers import DATA_LOGGER
from homeassistant.components.logger.llm import (
    GetLogLevelsTool,
    SetLogLevelTool,
    async_get_tools,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType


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
async def setup_logger(hass: HomeAssistant) -> None:
    """Set up the logger integration."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "default": "warning",
                "logs": {"homeassistant.components.sun": "error"},
            }
        },
    )


async def _call(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tool: llm.Tool,
    tool_args: JsonObjectType,
) -> llm.ToolResult:
    """Call a tool and return its result."""
    return await tool.async_call(hass, llm.ToolInput(tool.name, tool_args), llm_context)


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test the tools are only returned for the Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None

    tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert tools is not None
    assert [tool.name for tool in tools.tools] == [
        "logger__get_log_levels",
        "logger__set_log_level",
    ]
    assert tools.prompt is None


@pytest.mark.parametrize(
    "tool",
    [
        pytest.param(GetLogLevelsTool(), id="get_log_levels"),
        pytest.param(SetLogLevelTool(), id="set_log_level"),
    ],
)
def test_parameters_openapi(tool: llm.Tool, snapshot: SnapshotAssertion) -> None:
    """Test that the tool schemas can be exported for LLM clients."""
    assert probatio.to_openapi(tool.parameters) == snapshot


@pytest.mark.usefixtures("setup_logger")
async def test_get_log_levels_without_settings(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting the log levels without stored settings."""
    result = await _call(hass, llm_context, GetLogLevelsTool(), {})

    assert result.data == {"default": "warning", "integrations": [], "modules": []}


@pytest.mark.usefixtures("setup_logger")
async def test_get_requested_log_levels(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting the log levels of requested integrations and modules."""
    result = await _call(
        hass,
        llm_context,
        GetLogLevelsTool(),
        {"integrations": ["sun"], "modules": ["aiohue"]},
    )

    assert result.data == {
        "default": "warning",
        "integrations": [{"domain": "sun", "level": "error", "setting": None}],
        "modules": [{"module": "aiohue", "level": "warning", "setting": None}],
    }


@pytest.mark.usefixtures("setup_logger")
async def test_set_and_get_log_levels(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test setting log levels and getting them back."""
    result = await _call(
        hass,
        llm_context,
        SetLogLevelTool(),
        {"integration": "sun", "level": "DEBUG"},
    )
    assert result.data == {"level": "debug"}
    assert not result.error

    result = await _call(
        hass,
        llm_context,
        SetLogLevelTool(),
        {"module": "aiohue", "level": "info", "persistence": "permanent"},
    )
    assert result.data == {"level": "info"}

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.sun": logging.DEBUG,
        "aiohue": logging.INFO,
    }

    result = await _call(hass, llm_context, GetLogLevelsTool(), {})
    assert result.data == {
        "default": "warning",
        "integrations": [
            {
                "domain": "sun",
                "level": "debug",
                "setting": {"level": "debug", "persistence": "none"},
            }
        ],
        "modules": [
            {
                "module": "aiohue",
                "level": "info",
                "setting": {"level": "info", "persistence": "permanent"},
            }
        ],
    }

    # The setting of a module is not the setting of an integration
    result = await _call(
        hass, llm_context, GetLogLevelsTool(), {"integrations": ["aiohue"]}
    )
    assert result.data["integrations"] == [
        {"domain": "aiohue", "level": "warning", "setting": None}
    ]

    result = await _call(
        hass,
        llm_context,
        SetLogLevelTool(),
        {"integration": "sun", "level": "notset"},
    )
    assert result.data == {"level": "warning"}

    result = await _call(hass, llm_context, GetLogLevelsTool(), {})
    assert result.data["integrations"] == []


@pytest.mark.usefixtures("setup_logger")
async def test_set_log_level_unknown_integration(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test setting the log level of an integration that does not exist."""
    result = await _call(
        hass,
        llm_context,
        SetLogLevelTool(),
        {"integration": "not_an_integration", "level": "debug"},
    )

    assert result.error
    assert result.data == {"error": "Integration not_an_integration not found"}
    assert hass.data[DATA_LOGGER].settings.async_get_settings() == {}


@pytest.mark.usefixtures("setup_logger")
async def test_set_log_level_without_target(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test setting a log level without an integration or a module."""
    result = await _call(hass, llm_context, SetLogLevelTool(), {"level": "debug"})

    assert result.error
    assert result.data == {"error": "Give an integration or a module"}


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param(
            {"integration": "sun", "module": "aiohue", "level": "debug"},
            id="integration_and_module",
        ),
        pytest.param({"integration": "sun", "level": "verbose"}, id="invalid_level"),
        pytest.param({"integration": "sun"}, id="missing_level"),
        pytest.param(
            {"integration": "sun", "level": "debug", "persistence": "always"},
            id="invalid_persistence",
        ),
    ],
)
def test_set_log_level_invalid_arguments(tool_args: JsonObjectType) -> None:
    """Test the set tool rejects invalid arguments."""
    with pytest.raises(probatio.Invalid):
        SetLogLevelTool().parameters(tool_args)
