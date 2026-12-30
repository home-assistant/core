"""Tests for the DHCP Discovery LLM tools."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import aiodhcpwatcher
import pytest
from pytest_homeassistant.common import MockUser

from homeassistant.components.dhcp import DOMAIN
from homeassistant.core import EVENT_HOMEASSISTANT_STARTED, Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LIST_DEVICES_TOOL = "dhcp__list_devices"

PRINTER = {
    "mac_address": "44:44:33:11:23:12",
    "ip_address": "192.168.1.9",
    "hostname": "printer",
}
CAMERA = {
    "mac_address": "44:44:33:11:23:13",
    "ip_address": "192.168.1.10",
    "hostname": "camera",
}
PLUG = {
    "mac_address": "44:44:33:11:23:14",
    "ip_address": "2001:db8::5",
    "hostname": "plug",
}


@pytest.fixture
async def dhcp_request(
    hass: HomeAssistant,
    socket_enabled: None,
) -> Callable[[aiodhcpwatcher.DHCPRequest], None]:
    """Set up the integration and return the callback for a DHCP request."""
    callbacks: list[Callable[[aiodhcpwatcher.DHCPRequest], None]] = []

    async def mock_start(
        callback: Callable[[aiodhcpwatcher.DHCPRequest], None],
        if_indexes: list[int] | None = None,
    ) -> None:
        callbacks.append(callback)

    with (
        patch("homeassistant.components.dhcp.aiodhcpwatcher.async_start", mock_start),
        patch("homeassistant.components.dhcp.DiscoverHosts"),
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
    return callbacks[0]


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


@pytest.mark.usefixtures("dhcp_request")
async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [LIST_DEVICES_TOOL]
    assert tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


async def test_list_devices(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    dhcp_request: Callable[[aiodhcpwatcher.DHCPRequest], None],
) -> None:
    """Test the devices are listed, sorted by the value of the IP address."""
    for device in (PLUG, CAMERA, PRINTER):
        dhcp_request(
            aiodhcpwatcher.DHCPRequest(
                device["ip_address"], device["hostname"], device["mac_address"]
            )
        )

    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL)

    assert result == {"devices": [PRINTER, CAMERA, PLUG], "total": 3}


@pytest.mark.parametrize(
    ("offset", "addresses", "next_offset"),
    [
        pytest.param(
            0, ["192.168.1.9", "192.168.1.10"], {"next_offset": 2}, id="first"
        ),
        pytest.param(2, ["2001:db8::5"], {}, id="last"),
        pytest.param(3, [], {}, id="past_the_end"),
    ],
)
async def test_list_devices_paging(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    dhcp_request: Callable[[aiodhcpwatcher.DHCPRequest], None],
    offset: int,
    addresses: list[str],
    next_offset: dict[str, int],
) -> None:
    """Test a long list is returned in parts."""
    for device in (PLUG, CAMERA, PRINTER):
        dhcp_request(
            aiodhcpwatcher.DHCPRequest(
                device["ip_address"], device["hostname"], device["mac_address"]
            )
        )

    with patch("homeassistant.components.dhcp.llm._MAX_DEVICES", 2):
        result = await _async_call_tool(
            hass, hass_admin_user, LIST_DEVICES_TOOL, {"offset": offset}
        )

    assert [device["ip_address"] for device in result.pop("devices")] == addresses
    assert result == {"total": 3, **next_offset}
