"""Tests for the Thread LLM API."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion
from zeroconf import DNSCache, ServiceInfo

from homeassistant.components.thread import dataset_store
from homeassistant.components.thread.border_router import (
    ThreadBorderRouter,
    async_register_border_router,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from . import (
    DATASET_1,
    DATASET_2,
    TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    TEST_BORDER_AGENT_ID,
)

LIST_NETWORKS_TOOL = "thread__list_networks"
LIST_BORDER_ROUTERS_TOOL = "thread__list_border_routers"

ROUTER_HOME_ASSISTANT = ServiceInfo(
    type_="_meshcop._udp.local.",
    name="HomeAssistant OpenThreadBorderRouter #0BBF._meshcop._udp.local.",
    addresses=["127.0.0.1", "fe80::10ed:6406:4ee9:85e5"],
    port=8080,
    server="core-silabs-multiprotocol.local.",
    properties={
        b"rv": b"1",
        b"vn": b"HomeAssistant",
        b"mn": b"OpenThreadBorderRouter",
        b"nn": b"OpenThreadDemo",
        b"xp": bytes.fromhex("1111111122222222"),
        b"tv": b"1.3.0",
        b"xa": TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        b"id": TEST_BORDER_AGENT_ID,
        b"sb": b"\x00\x00\x01\xb1",
        b"at": b"\x00\x00\x00\x00\x00\x01\x00\x00",
    },
)
ROUTER_GOOGLE = ServiceInfo(
    type_="_meshcop._udp.local.",
    name="Google-Nest-Hub-#ABED._meshcop._udp.local.",
    addresses=["192.168.0.124"],
    port=49191,
    server="2d99f293-cd8e-2770-8dd2-6675de9fa000.local.",
    properties={
        b"rv": b"1",
        b"vn": b"Google Inc.",
        b"mn": b"Google Nest Hub",
        b"nn": b"NEST-PAN-E1AF",
        b"xp": b"\x9eu\xe2V\xf6\x14\t\xa3",
        b"tv": b"1.3.0",
        b"xa": b"\xf6\xa9\x9bBZg\xab\xed",
    },
)


def _mock_border_router(**overrides: Any) -> AsyncMock:
    """Return a border router which reads fine unless overridden."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_border_agent_id.return_value = TEST_BORDER_AGENT_ID
    border_router.async_get_extended_address.return_value = (
        TEST_BORDER_AGENT_EXTENDED_ADDRESS
    )
    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(DATASET_1)
    border_router.configure_mock(**overrides)
    return border_router


async def _async_get_api(
    hass: HomeAssistant, user: MockUser, api_id: str = DOMAIN
) -> llm.APIInstance:
    """Return an LLM API."""
    assert await async_setup_component(hass, DOMAIN, {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant, hass_admin_user: MockUser, name: str
) -> Any:
    """Call a tool of the Thread API."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    result = await llm_api.async_call_tool(llm.ToolInput(tool_name=name, tool_args={}))
    return result.data


async def test_api(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test the API has the tools, and only for admin users."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "Thread"
    tools = llm_api.tools
    assert [tool.name for tool in tools] == [
        LIST_NETWORKS_TOOL,
        LIST_BORDER_ROUTERS_TOOL,
    ]
    assert all(
        tool.annotations
        == llm.ToolAnnotations(
            read_only=True, destructive=False, idempotent=True, open_world=False
        )
        for tool in tools
    )

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


async def test_not_in_home_assistant_api(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tools are not in the Home Assistant API."""
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


async def test_list_networks(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the networks are listed without their datasets."""
    await dataset_store.async_add_dataset(hass, "Google", DATASET_1)
    await dataset_store.async_add_dataset(hass, "otbr", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    ids = list(store.datasets)
    store.preferred_dataset = ids[1]
    store.async_set_preferred_border_agent(
        ids[1], TEST_BORDER_AGENT_ID.hex(), TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    )

    result = await _async_call_tool(hass, hass_admin_user, LIST_NETWORKS_TOOL)

    assert [network.pop("dataset_id") for network in result["networks"]] == ids
    assert all(network.pop("created") for network in result["networks"])
    assert result == snapshot
    # The network key of the test datasets
    assert "00112233445566778899aabbccddeeff" not in str(result).lower()
    assert DATASET_1.lower() not in str(result).lower()


async def test_list_networks_empty(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test no stored network."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_NETWORKS_TOOL)

    assert result == {"networks": []}


async def test_list_border_routers(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mock_async_zeroconf: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the discovered and the managed border routers are listed."""
    cache = mock_async_zeroconf.zeroconf.cache = DNSCache()
    for router in (ROUTER_HOME_ASSISTANT, ROUTER_GOOGLE):
        cache.async_add_records(
            [
                *router.dns_addresses(),
                router.dns_service(),
                router.dns_text(),
                router.dns_pointer(),
            ]
        )
    async_register_border_router(hass, "otbr", _mock_border_router())
    async_register_border_router(
        hass,
        "broken",
        _mock_border_router(
            **{"async_get_border_agent_id.side_effect": HomeAssistantError("Boom")}
        ),
    )

    result = await _async_call_tool(hass, hass_admin_user, LIST_BORDER_ROUTERS_TOOL)

    assert result == snapshot
    assert [router["vendor_name"] for router in result["discovered"]] == [
        "Google Inc.",
        "HomeAssistant",
    ]
    assert result["managed_unreadable"] == 1
    # The managed border router is found in the discovered ones
    assert result["managed"][0]["extended_address"] in [
        router["extended_address"] for router in result["discovered"]
    ]
    assert DATASET_1.lower() not in str(result).lower()


async def test_list_border_routers_empty(
    hass: HomeAssistant, hass_admin_user: MockUser, mock_async_zeroconf: MagicMock
) -> None:
    """Test no border router."""
    mock_async_zeroconf.zeroconf.cache = DNSCache()

    result = await _async_call_tool(hass, hass_admin_user, LIST_BORDER_ROUTERS_TOOL)

    assert result == {"discovered": [], "managed": [], "managed_unreadable": 0}
