"""Test the OpenWeatherMap repairs."""

from unittest.mock import AsyncMock

from pyopenweathermap import RequestError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.openweathermap.const import DOMAIN, OWM_MODE_V30
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_MODE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component


@pytest.mark.parametrize("mode", ["v2.5"], indirect=True)
@pytest.mark.parametrize(
    ("validate_key", "error"),
    [
        pytest.param(
            {"side_effect": RequestError("oops")}, "cannot_connect", id="cannot_connect"
        ),
        pytest.param({"return_value": False}, "invalid_api_key", id="invalid_api_key"),
    ],
)
async def test_deprecated_v25_repair_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    owm_client_mock: AsyncMock,
    mock_config_entry: MockConfigEntry,
    validate_key: dict[str, Exception | bool],
    error: str,
) -> None:
    """Test migrating to API v3.0 after an error."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    issue_id = f"deprecated_v25_{mock_config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "migrate"

    owm_client_mock.validate_key.configure_mock(**validate_key)
    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "migrate"
    assert result["errors"] == {"base": error}

    owm_client_mock.validate_key.configure_mock(side_effect=None, return_value=True)
    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.options[CONF_MODE] == OWM_MODE_V30
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
