"""Tests for the hardware LLM tools."""

from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockUser

from homeassistant.components.hardware.const import DATA_HARDWARE, DOMAIN
from homeassistant.components.hardware.llm import async_get_tools
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "hardware__get_system_status"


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


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test async_get_tools returns tools only for Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None

    ha_tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert ha_tools is not None
    assert [tool.name for tool in ha_tools.tools] == [TOOL_NAME]
    assert ha_tools.prompt is None


async def test_get_system_status(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> None:
    """Test the system status tool through the Home Assistant API."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)

    api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)
    tool = next(tool for tool in api.tools if tool.name == TOOL_NAME)
    assert tool.integration == DOMAIN
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    psutil = hass.data[DATA_HARDWARE].system_status.ha_psutil.psutil
    with (
        patch.object(psutil, "cpu_percent", return_value=12.4) as mock_cpu_percent,
        patch.object(
            psutil,
            "virtual_memory",
            return_value=Mock(
                total=4096 * 1024**2, available=1024 * 1024**2, percent=75.0
            ),
        ),
        patch.object(
            psutil,
            "disk_usage",
            return_value=Mock(
                total=64 * 1024**3,
                used=16 * 1024**3,
                free=45 * 1024**3,
                percent=26.2,
            ),
        ) as mock_disk_usage,
    ):
        result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))

    assert result == llm.ToolResult(
        data={
            "result": {
                "cpu_percent": 12,
                "memory_total_mb": 4096.0,
                "memory_used_mb": 3072.0,
                "memory_free_mb": 1024.0,
                "memory_used_percent": 75.0,
                "disk_total_gb": 64.0,
                "disk_used_gb": 16.0,
                "disk_free_gb": 45.0,
                "disk_used_percent": 26.2,
            }
        }
    )
    # A blocking interval keeps the result apart from the status subscription
    mock_cpu_percent.assert_called_once_with(interval=1)
    mock_disk_usage.assert_called_once_with(hass.config.config_dir)


async def test_get_system_status_disk_error(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> None:
    """Test a disk that cannot be read gives a tool error."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)

    psutil = hass.data[DATA_HARDWARE].system_status.ha_psutil.psutil
    with (
        patch.object(psutil, "cpu_percent", return_value=12.4),
        patch.object(psutil, "disk_usage", side_effect=OSError("Input/output error")),
        pytest.raises(HomeAssistantError, match="could not be read"),
    ):
        await api.async_call_tool(llm.ToolInput(TOOL_NAME, {}))
