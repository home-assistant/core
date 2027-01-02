"""Tests for the logger LLM tools."""

import asyncio
from collections.abc import Generator
import logging

import probatio
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.logger import DOMAIN
from homeassistant.components.logger.helpers import DATA_LOGGER, LoggerSetting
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


@pytest.fixture(autouse=True)
def restore_logger_levels() -> Generator[None]:
    """Restore the levels of the loggers the tests change."""
    loggers = [
        logging.getLogger(name)
        for name in (
            "aiohue",
            "custom_components.test",
            "homeassistant.components",
            "homeassistant.components.sun",
            "homeassistant.components.test",
            "sun",
        )
    ]
    levels = [logger.level for logger in loggers]
    yield
    for logger, level in zip(loggers, levels, strict=True):
        # Bypass the logger integration, which ignores overridden loggers
        logging.Logger.setLevel(logger, level)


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

    assert result.data == {"default": "warning", "integrations": []}


@pytest.mark.usefixtures("setup_logger")
async def test_get_requested_log_levels(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting the log levels of requested integrations."""
    result = await _call(
        hass, llm_context, GetLogLevelsTool(), {"integrations": ["sun"]}
    )

    assert result.data == {
        "default": "warning",
        "integrations": [{"domain": "sun", "level": "error", "setting": None}],
    }


@pytest.mark.usefixtures("setup_logger")
async def test_set_and_get_log_levels(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test setting a log level, getting it back and removing it."""
    result = await _call(
        hass,
        llm_context,
        SetLogLevelTool(),
        {"integration": "sun", "level": "DEBUG", "persistence": "permanent"},
    )
    assert result.data == {"level": "debug"}
    assert not result.error
    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.sun": logging.DEBUG
    }

    result = await _call(hass, llm_context, GetLogLevelsTool(), {})
    assert result.data == {
        "default": "warning",
        "integrations": [
            {
                "domain": "sun",
                "level": "debug",
                "setting": {"level": "debug", "persistence": "permanent"},
            }
        ],
    }

    # Removing the setting goes back to the level from configuration.yaml, and
    # removing it again changes nothing
    for _ in range(2):
        result = await _call(
            hass,
            llm_context,
            SetLogLevelTool(),
            {"integration": "sun", "level": "notset"},
        )
        assert result.data == {"level": "error"}

    result = await _call(hass, llm_context, GetLogLevelsTool(), {})
    assert result.data["integrations"] == []


@pytest.mark.usefixtures("setup_logger")
async def test_notset_keeps_module_setting(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test notset leaves a module setting with the name of the integration."""
    module_setting = LoggerSetting(level="INFO", persistence="none", type="module")
    await hass.data[DATA_LOGGER].settings.async_update(hass, "sun", module_setting)

    result = await _call(
        hass, llm_context, GetLogLevelsTool(), {"integrations": ["sun"]}
    )
    assert result.data["integrations"] == [
        {"domain": "sun", "level": "error", "setting": None}
    ]

    result = await _call(
        hass, llm_context, SetLogLevelTool(), {"integration": "sun", "level": "notset"}
    )

    assert result.data == {"level": "error"}
    assert hass.data[DATA_LOGGER].settings.async_get_settings() == {
        "sun": module_setting
    }


@pytest.mark.usefixtures("setup_logger")
async def test_set_keeps_module_setting(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test a level is not set when it would replace a module setting."""
    module_setting = LoggerSetting(level="INFO", persistence="none", type="module")
    await hass.data[DATA_LOGGER].settings.async_update(hass, "sun", module_setting)

    result = await _call(
        hass, llm_context, SetLogLevelTool(), {"integration": "sun", "level": "debug"}
    )

    assert result.error
    assert result.data == {
        "error": (
            "A log level is stored for the sun module, which has the same name. "
            "Setting the integration would replace it."
        )
    }
    assert hass.data[DATA_LOGGER].settings.async_get_settings() == {
        "sun": module_setting
    }
    assert logging.getLogger("homeassistant.components.sun").level == logging.ERROR


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_custom_integration_log_level(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test the tools report the level of the custom integration package."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"default": "warning", "logs": {"homeassistant.components": "error"}}},
    )

    result = await _call(
        hass, llm_context, GetLogLevelsTool(), {"integrations": ["test"]}
    )
    assert result.data["integrations"] == [
        {"domain": "test", "level": "warning", "setting": None}
    ]

    result = await _call(
        hass, llm_context, SetLogLevelTool(), {"integration": "test", "level": "debug"}
    )
    assert result.data == {"level": "debug"}

    result = await _call(
        hass, llm_context, SetLogLevelTool(), {"integration": "test", "level": "notset"}
    )
    assert result.data == {"level": "warning"}


@pytest.mark.usefixtures("setup_logger")
async def test_get_log_level_invalid_domain(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting the log level of an invalid integration domain."""
    result = await _call(
        hass,
        llm_context,
        GetLogLevelsTool(),
        {"integrations": ["homeassistant.components.sun"]},
    )

    assert result.data["integrations"] == [
        {"domain": "homeassistant.components.sun", "level": "warning", "setting": None}
    ]


@pytest.mark.usefixtures("setup_logger")
async def test_get_log_level_repeated_domain(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test a repeated integration domain that is not loaded yet."""
    async with asyncio.timeout(5):
        result = await _call(
            hass,
            llm_context,
            GetLogLevelsTool(),
            {"integrations": ["not_loaded", "not_loaded"]},
        )

    assert result.data["integrations"] == [
        {"domain": "not_loaded", "level": "warning", "setting": None}
    ]


@pytest.mark.parametrize(
    ("stored_level", "level"),
    [("WARN", "warning"), ("FATAL", "critical")],
)
@pytest.mark.usefixtures("setup_logger")
async def test_get_log_level_alias(
    hass: HomeAssistant, llm_context: llm.LLMContext, stored_level: str, level: str
) -> None:
    """Test a stored level alias is returned with the name the set tool accepts."""
    await hass.data[DATA_LOGGER].settings.async_update(
        hass,
        "sun",
        LoggerSetting(level=stored_level, persistence="none", type="integration"),
    )

    result = await _call(hass, llm_context, GetLogLevelsTool(), {})

    assert result.data["integrations"] == [
        {
            "domain": "sun",
            "level": level,
            "setting": {"level": level, "persistence": "none"},
        }
    ]


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"integration": "not_an_integration", "level": "debug"},
            "Integration not_an_integration not found",
            id="unknown_integration",
        ),
        pytest.param(
            {"integration": "homeassistant.components.sun", "level": "debug"},
            "Integration homeassistant.components.sun not found",
            id="invalid_domain",
        ),
    ],
)
@pytest.mark.usefixtures("setup_logger")
async def test_set_log_level_error(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tool_args: JsonObjectType,
    error: str,
) -> None:
    """Test the set tool returns an error and changes nothing."""
    result = await _call(hass, llm_context, SetLogLevelTool(), tool_args)

    assert result.error
    assert result.data == {"error": error}
    assert hass.data[DATA_LOGGER].settings.async_get_settings() == {}


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({"integration": "", "level": "debug"}, id="empty_integration"),
        pytest.param({"level": "debug"}, id="missing_integration"),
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
