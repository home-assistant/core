"""Tests for the Debug console integration setup."""

import pytest
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.debug_console.const import (
    CONF_CONVERSATION,
    CONF_MCP,
    DOMAIN,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="empty-config"),
        pytest.param({CONF_MCP: True}, id="mcp"),
        pytest.param({CONF_CONVERSATION: True}, id="conversation"),
        pytest.param({CONF_MCP: True, CONF_CONVERSATION: True}, id="both"),
    ],
)
async def test_setup(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    config: dict[str, bool],
) -> None:
    """YAML agent permissions do not bypass the browser console warning."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "debug_console/info"})
    msg = await client.receive_json()

    assert msg["result"] == {"warning_required": True}

    await client.send_json_auto_id(
        {"type": "debug_console/execute", "session_id": "test", "code": "42"}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "warning_not_accepted"


@pytest.mark.parametrize("option", [CONF_MCP, CONF_CONVERSATION])
async def test_invalid_agent_permission(hass: HomeAssistant, option: str) -> None:
    """Reject invalid boolean options during integration setup."""
    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: {option: "invalid"}})
