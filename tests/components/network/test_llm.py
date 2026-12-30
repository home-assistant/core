"""Tests for the Network Configuration LLM tools."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockUser

from homeassistant.components.network.const import (
    ATTR_CONFIGURED_ADAPTERS,
    DOMAIN,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

GET_ADAPTERS_TOOL = "network__get_adapters"

ETH0 = {
    "name": "eth0",
    "default": False,
    "auto": False,
    "ipv4": [],
    "ipv6": ["2001:db8::/8"],
}
LO0 = {
    "name": "lo0",
    "default": False,
    "auto": False,
    "ipv4": ["127.0.0.1/8"],
    "ipv6": [],
}
ETH1 = {
    "name": "eth1",
    "default": True,
    "auto": True,
    "ipv4": ["192.168.1.5/23"],
    "ipv6": [],
}
VTUN0 = {
    "name": "vtun0",
    "default": False,
    "auto": False,
    "ipv4": ["169.254.3.2/16"],
    "ipv6": [],
}


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str
) -> llm.APIInstance:
    """Return an LLM API."""
    assert await async_setup_component(hass, "llm", {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    name: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Call a tool of the Home Assistant API."""
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


@pytest.mark.usefixtures("mock_socket_no_loopback")
async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [GET_ADAPTERS_TOOL]
    assert tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


@pytest.mark.usefixtures("mock_socket_no_loopback")
@pytest.mark.parametrize(
    ("configured", "enabled"),
    [
        pytest.param([], ["eth1"], id="selected_by_home_assistant"),
        pytest.param(["eth0", "vtun0"], ["eth0", "vtun0"], id="selected_by_user"),
    ],
)
async def test_get_adapters(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
    configured: list[str],
    enabled: list[str],
) -> None:
    """Test the adapters are returned with their addresses and selection."""
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "key": STORAGE_KEY,
        "data": {ATTR_CONFIGURED_ADAPTERS: configured},
    }
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()

    result = await _async_call_tool(hass, hass_admin_user, GET_ADAPTERS_TOOL)

    assert result == {
        "adapters": [
            {**adapter, "enabled": adapter["name"] in enabled}
            for adapter in (ETH0, LO0, ETH1, VTUN0)
        ],
        "configured_adapters": configured,
    }
