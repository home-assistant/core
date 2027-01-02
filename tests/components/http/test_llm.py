"""Tests for the HTTP LLM tools."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.http import DOMAIN
from homeassistant.components.http.ban import KEY_BAN_MANAGER, IpBan
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LIST_IP_BANS_TOOL = "http__list_ip_bans"
GET_CONFIG_TOOL = "http__get_config"
BANNED_AT = datetime(2026, 12, 1, 12, tzinfo=UTC)


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str, config: dict[str, Any]
) -> llm.APIInstance:
    """Set up the HTTP integration and return an LLM API."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
    assert await async_setup_component(hass, "llm", {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST, {})
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(
        hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT, {}
    )
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [LIST_IP_BANS_TOOL, GET_CONFIG_TOOL]
    assert [tool.annotations for tool in tools] == [
        llm.ToolAnnotations(
            read_only=True, destructive=False, idempotent=True, open_world=False
        )
    ] * 2


@pytest.mark.parametrize(
    ("bans", "result"),
    [
        pytest.param([], {"ip_ban_enabled": True, "bans": []}, id="no_bans"),
        pytest.param(
            [
                IpBan("200.201.202.203", BANNED_AT),
                IpBan("2001:db8::1", BANNED_AT + timedelta(hours=1)),
                # A time without a time zone is local time, which is US/Pacific
                IpBan("100.64.0.201", datetime(2026, 12, 1, 3)),
            ],
            {
                "ip_ban_enabled": True,
                "bans": [
                    {
                        "ip_address": "2001:db8::1",
                        "banned_at": "2026-12-01T13:00:00+00:00",
                    },
                    {
                        "ip_address": "200.201.202.203",
                        "banned_at": "2026-12-01T12:00:00+00:00",
                    },
                    {
                        "ip_address": "100.64.0.201",
                        "banned_at": "2026-12-01T11:00:00+00:00",
                    },
                ],
            },
            id="newest_first",
        ),
    ],
)
async def test_list_ip_bans(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    bans: list[IpBan],
    result: dict[str, Any],
) -> None:
    """Test the banned IP addresses are returned."""
    llm_api = await _async_get_api(
        hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT, {}
    )
    hass.http.app[KEY_BAN_MANAGER].ip_bans_lookup = {
        ban.ip_address: ban for ban in bans
    }

    tool_result = await llm_api.async_call_tool(llm.ToolInput(LIST_IP_BANS_TOOL, {}))

    assert tool_result == llm.ToolResult(data=result)


async def test_list_ip_bans_truncated(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test only the newest bans are returned when there are too many."""
    llm_api = await _async_get_api(
        hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT, {}
    )
    bans = [
        IpBan(f"200.201.202.{number}", BANNED_AT + timedelta(minutes=number))
        for number in range(101)
    ]
    hass.http.app[KEY_BAN_MANAGER].ip_bans_lookup = {
        ban.ip_address: ban for ban in bans
    }

    tool_result = await llm_api.async_call_tool(llm.ToolInput(LIST_IP_BANS_TOOL, {}))

    assert tool_result.data["truncated"] is True
    assert [ban["ip_address"] for ban in tool_result.data["bans"]] == [
        f"200.201.202.{number}" for number in range(100, 0, -1)
    ]


async def test_list_ip_bans_disabled(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tool tells that Home Assistant does not ban addresses."""
    llm_api = await _async_get_api(
        hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT, {"ip_ban_enabled": False}
    )

    tool_result = await llm_api.async_call_tool(llm.ToolInput(LIST_IP_BANS_TOOL, {}))

    assert tool_result == llm.ToolResult(data={"ip_ban_enabled": False, "bans": []})


@pytest.mark.parametrize(
    ("config", "reverts"),
    [
        pytest.param({}, False, id="default"),
        pytest.param(
            {
                "use_x_forwarded_for": True,
                "trusted_proxies": ["172.30.33.0/24"],
                "login_attempts_threshold": 5,
            },
            True,
            id="pending",
        ),
    ],
)
async def test_get_config(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    config: dict[str, Any],
    reverts: bool,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the HTTP configuration is returned."""
    llm_api = await _async_get_api(
        hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT, config
    )

    tool_result = await llm_api.async_call_tool(llm.ToolInput(GET_CONFIG_TOOL, {}))

    assert tool_result.error is False
    assert tool_result.data == snapshot(exclude=props("created_at", "revert_at"))
    # The trial of a configuration from YAML ends at a time that is not fixed
    assert (tool_result.data["revert_at"] is not None) is reverts


async def test_get_config_live_server(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the state of the running server is not taken from the configuration."""
    llm_api = await _async_get_api(
        hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT, {}
    )
    hass.http.server_port = 8124
    hass.http.context = Mock()

    tool_result = await llm_api.async_call_tool(llm.ToolInput(GET_CONFIG_TOOL, {}))

    assert tool_result.data["server"] == {"port": 8124, "ssl": True}
    assert tool_result.data["stable"]["server_port"] == 8123
    assert "ssl_certificate" not in tool_result.data["stable"]
