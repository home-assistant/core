"""Tests for the Model Context Protocol diagnostics."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mcp.const import (
    CONF_TOOL_MODE,
    CONF_TOOLS,
    DOMAIN,
    ToolMode,
)
from homeassistant.const import CONF_API_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant

from .conftest import API_TOKEN, TEST_API_NAME


@pytest.mark.parametrize(
    ("entry_data", "entry_options"),
    [
        pytest.param({CONF_URL: "http://1.1.1.1/sse"}, {}, id="no_auth"),
        pytest.param(
            {CONF_URL: "http://1.1.1.1/sse", CONF_API_TOKEN: API_TOKEN},
            {},
            id="api_token",
        ),
        pytest.param(
            {CONF_URL: "http://1.1.1.1/sse"},
            {CONF_TOOL_MODE: ToolMode.BLOCK, CONF_TOOLS: ["search_memory"]},
            id="disabled_tool",
        ),
    ],
)
@pytest.mark.usefixtures("mcp_session")
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    entry_data: dict[str, str],
    entry_options: dict[str, Any],
) -> None:
    """Test config entry diagnostics."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=entry_data, options=entry_options, title=TEST_API_NAME
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
        == snapshot
    )
