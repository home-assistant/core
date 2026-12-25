"""Tests for IRM KMI repairs."""

from unittest.mock import AsyncMock, patch

import probatio
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.irm_kmi.const import DOMAIN
from homeassistant.components.irm_kmi.repairs import (
    OutOfBeLuxRepairFlow,
    async_create_fix_flow,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

ISSUE_ID = "out_of_be_lux_ENTRYID"
ENTRY_ID = "ENTRYID"
ISSUE_DATA = {"config_entry_id": ENTRY_ID, "location": "Amsterdam"}


async def _make_flow(hass: HomeAssistant) -> OutOfBeLuxRepairFlow:
    """Build a flow the same way the repairs flow manager does."""
    flow = await async_create_fix_flow(hass, ISSUE_ID, ISSUE_DATA)
    flow.hass = hass
    flow.data = ISSUE_DATA
    return flow


async def test_step_init_shows_confirm_form(hass: HomeAssistant) -> None:
    """Init always routes to the confirm form and fills in the location."""
    flow = await _make_flow(hass)
    result = await flow.async_step_init()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"location": "Amsterdam"}
    assert result["errors"] is None
    assert isinstance(result["data_schema"], probatio.Schema)


async def test_confirm_without_input_shows_form(hass: HomeAssistant) -> None:
    """No user input -> show the confirmation form."""
    flow = await _make_flow(hass)
    result = await flow.async_step_confirm()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"location": "Amsterdam"}
    assert isinstance(result["data_schema"], probatio.Schema)


async def test_confirm_removes_config_entry_and_finishes(
    hass: HomeAssistant,
) -> None:
    """Confirming removes the config entry and finishes the flow."""
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, title="Amsterdam")
    entry.add_to_hass(hass)

    flow = await _make_flow(hass)
    result = await flow.async_step_confirm(user_input={})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {}
    assert hass.config_entries.async_get_entry(ENTRY_ID) is None


async def test_confirm_calls_async_remove_with_entry_id(
    hass: HomeAssistant,
) -> None:
    """The config entry id comes from the issue data."""
    flow = await _make_flow(hass)

    with patch.object(
        hass.config_entries, "async_remove", new_callable=AsyncMock
    ) as mock_remove:
        result = await flow.async_step_confirm(user_input={})

    mock_remove.assert_awaited_once_with(ENTRY_ID)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {}
