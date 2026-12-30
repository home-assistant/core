"""Tests for the SSDP LLM tools."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.ssdp import DOMAIN
from homeassistant.components.ssdp.const import SSDP_SCANNER
from homeassistant.core import EVENT_HOMEASSISTANT_STARTED, Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from . import _ssdp_headers, init_ssdp_component

LIST_DEVICES_TOOL = "ssdp__list_devices"

TV = {
    "name": "Bedroom TV",
    "manufacturer": "Example",
    "model": "TV 1",
    "udn": "uuid:tv",
    "location": "http://1.1.1.1",
    "search_targets": ["upnp:rootdevice", "urn:example:service:Media:1"],
}
ROUTER = {
    "name": None,
    "manufacturer": None,
    "model": None,
    "udn": "uuid:router",
    "location": "http://1.1.1.2",
    "search_targets": ["upnp:rootdevice"],
}


@pytest.fixture
async def devices(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_flow_init: AsyncMock,
) -> None:
    """Set up the integration with a TV with two search targets and a router."""
    aioclient_mock.get(
        "http://1.1.1.1",
        text="""
<root>
  <device>
    <deviceType>Paulus</deviceType>
    <friendlyName>Bedroom TV</friendlyName>
    <manufacturer>Example</manufacturer>
    <modelName>TV 1</modelName>
  </device>
</root>
    """,
    )
    # A device without a description that can be read
    aioclient_mock.get("http://1.1.1.2", status=404)
    ssdp_listener = await init_ssdp_component(hass)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    for udn, target, location in (
        ("uuid:tv", "urn:example:service:Media:1", "http://1.1.1.1"),
        ("uuid:tv", "upnp:rootdevice", "http://1.1.1.1"),
        ("uuid:router", "upnp:rootdevice", "http://1.1.1.2"),
    ):
        ssdp_listener._on_search(
            _ssdp_headers(
                {
                    "st": target,
                    "location": location,
                    "usn": f"{udn}::{target}",
                    "_source": "search",
                }
            )
        )
    await hass.async_block_till_done(wait_background_tasks=True)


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


@pytest.mark.usefixtures("devices")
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


@pytest.mark.usefixtures("devices")
async def test_list_devices(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test each device is listed once, with all its search targets."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL)

    # A device without a name is sorted first
    assert result == {"devices": [ROUTER, TV], "total": 2}
    # The tool does not stay registered with the scanner
    assert hass.data[DOMAIN][SSDP_SCANNER]._callbacks == []


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize(
    ("offset", "udns", "next_offset"),
    [
        pytest.param(0, ["uuid:router"], {"next_offset": 1}, id="first"),
        pytest.param(1, ["uuid:tv"], {}, id="last"),
        pytest.param(2, [], {}, id="past_the_end"),
    ],
)
async def test_list_devices_paging(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    offset: int,
    udns: list[str],
    next_offset: dict[str, int],
) -> None:
    """Test a long list is returned in parts."""
    with patch("homeassistant.components.ssdp.llm._MAX_DEVICES", 1):
        result = await _async_call_tool(
            hass, hass_admin_user, LIST_DEVICES_TOOL, {"offset": offset}
        )

    assert [device["udn"] for device in result.pop("devices")] == udns
    assert result == {"total": 2, **next_offset}
