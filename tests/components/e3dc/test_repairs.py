"""Tests for the E3/DC repairs."""

from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

from aiohttp.test_utils import TestClient
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.e3dc.const import DOMAIN
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN, FlowType
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import MOCK_SERIAL, MOCK_TITLE, patch_temporary_unit, seed_identity

OTHER_SERIAL = "S10-99999999999"


async def _show_again(client: TestClient, flow_id: str) -> dict[str, Any]:
    resp = await client.get(f"/api/repairs/issues/fix/{flow_id}")
    assert resp.status == HTTPStatus.OK
    return await resp.json()


async def _submit(client: TestClient, flow_id: str) -> dict[str, Any]:
    return await process_repair_fix_flow(client, flow_id, json={})


@pytest.fixture(autouse=True)
async def setup_repairs(hass: HomeAssistant) -> None:
    """Set up the repairs integration."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})


@pytest.fixture
async def mismatched_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: None,
    mock_unit: MockModbusUnit,
) -> MockConfigEntry:
    """An entry whose address another power station answers at."""
    seed_identity(mock_unit, serial=OTHER_SERIAL)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    return mock_config_entry


async def test_serial_mismatch_opens_reconfigure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_connection: MockModbusConnection,
    mock_unit: MockModbusUnit,
    mismatched_entry: MockConfigEntry,
) -> None:
    """Test the serial number mismatch repair moves the entry to the new address."""
    issue_id = f"serial_mismatch_{mismatched_entry.entry_id}"
    client = await hass_client()

    # Open the repair, which shows both serial numbers
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "title": MOCK_TITLE,
        "expected": MOCK_SERIAL,
        "found": OTHER_SERIAL,
    }

    # Submit it, which hands off to the entry's reconfigure flow
    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_RECONFIGURE
    assert flows[0]["context"]["entry_id"] == mismatched_entry.entry_id
    assert result["next_flow"] == [FlowType.CONFIG_FLOW, flows[0]["flow_id"]]
    # Removed by the reload after a successful reconfigure instead
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Finish the reconfigure at the address the original power station answers at now
    seed_identity(mock_unit)
    with patch_temporary_unit(mock_connection):
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], {CONF_HOST: "192.168.1.200", CONF_PORT: 502}
        )
        await hass.async_block_till_done()

    # The reload loads the entry and removes the issue
    assert result["reason"] == "reconfigure_successful"
    assert mismatched_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_serial_mismatch_reuses_open_reconfigure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mismatched_entry: MockConfigEntry,
) -> None:
    """Test the repair continues a reconfigure flow the user already opened."""
    # Open a reconfigure flow before the repair
    reconfigure = await mismatched_entry.start_reconfigure_flow(hass)
    client = await hass_client()

    # Open and submit the repair
    result = await start_repair_fix_flow(
        client, DOMAIN, f"serial_mismatch_{mismatched_entry.entry_id}"
    )
    result = await process_repair_fix_flow(client, result["flow_id"], json={})

    # The repair hands off to the open flow without starting another
    assert result["next_flow"] == [FlowType.CONFIG_FLOW, reconfigure["flow_id"]]
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


@pytest.mark.parametrize(
    "step",
    [
        # The frontend asks for the open flow's current step again
        pytest.param(_show_again, id="show_again"),
        pytest.param(_submit, id="submit"),
    ],
)
async def test_serial_mismatch_resolved_while_open(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_unit: MockModbusUnit,
    mismatched_entry: MockConfigEntry,
    step: Callable[[TestClient, str], Awaitable[dict[str, Any]]],
) -> None:
    """Test the repair aborts once a reload removed its issue."""
    issue_id = f"serial_mismatch_{mismatched_entry.entry_id}"
    client = await hass_client()

    # Open the repair
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    # The original power station answers again, and a reload removes the issue
    seed_identity(mock_unit)
    await hass.config_entries.async_reload(mismatched_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # The repair aborts without opening a reconfigure flow
    result = await step(client, result["flow_id"])
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "issue_resolved"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
