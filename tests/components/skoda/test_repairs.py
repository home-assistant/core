"""Test the Škoda repairs."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.skoda import spin_missing_issue_id
from homeassistant.components.skoda.const import CONF_SPIN, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import SPIN

OCTAVIA = pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])


@OCTAVIA
@pytest.mark.usefixtures("mock_skoda_client")
async def test_spin_missing_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a repair issue asks for the S-PIN the vehicle needs."""
    await setup_integration(hass, mock_config_entry)

    issue = issue_registry.async_get_issue(
        DOMAIN, spin_missing_issue_id(mock_config_entry)
    )
    assert issue is not None
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "spin_missing"
    assert issue.translation_placeholders == {"name": mock_config_entry.title}

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize(
    ("vehicle_fixture", "entry_options"),
    [
        pytest.param("vehicle_combustion.json", {CONF_SPIN: SPIN}, id="spin_stored"),
        pytest.param("vehicle_electric.json", {}, id="spin_not_needed"),
    ],
)
async def test_no_spin_missing_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test no repair issue is raised when there is nothing to ask for."""
    await setup_integration(hass, mock_config_entry)

    assert not issue_registry.issues


@OCTAVIA
async def test_spin_missing_fix_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test fixing the repair issue stores the S-PIN and adds the entity."""
    assert await async_setup_component(hass, "repairs", {})
    await setup_integration(hass, mock_config_entry)
    issue_id = spin_missing_issue_id(mock_config_entry)
    assert not hass.states.async_entity_ids(CLIMATE_DOMAIN)

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "spin"
    assert result["errors"] == {}
    assert result["description_placeholders"] == {"name": mock_config_entry.title}

    result = await process_repair_fix_flow(
        client, result["flow_id"], json={CONF_SPIN: "12"}
    )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_SPIN: "invalid_spin"}

    result = await process_repair_fix_flow(
        client, result["flow_id"], json={CONF_SPIN: SPIN}
    )
    await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_SPIN: SPIN}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert hass.states.async_entity_ids(CLIMATE_DOMAIN) == [
        "climate.octavia_auxiliary_heating"
    ]
