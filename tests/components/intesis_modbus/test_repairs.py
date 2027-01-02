"""Tests for the Intesis Modbus repairs."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

from modbus_connection import ModbusSerialParams, ModbusTcpParams
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.intesis_modbus.const import CONF_UNIT_ID, DOMAIN
from homeassistant.components.modbus import ModbusDeviceInUseError
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN, FlowType
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import MOCK_USER_INPUT, seed_single_unit

IN_USE_PLACEHOLDERS = {
    "endpoint": "/dev/ttyUSB0",
    "existing_params": "19200 8E1",
    "params": "9600 8N2",
}


@pytest.fixture(autouse=True)
async def setup_repairs(hass: HomeAssistant) -> None:
    """Set up the repairs integration."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})


@pytest.fixture
async def wrong_model_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_connection: MockModbusConnection,
) -> MockConfigEntry:
    """An entry that fails to set up: a gateway of another brand answers."""
    mock_connection.for_unit(1).holding[49] = 0x0801
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    return mock_config_entry


async def test_wrong_model_is_repaired_by_reconfiguring(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    wrong_model_entry: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """The repair continues in a reconfigure flow, which sets the entry up again."""
    issue_id = f"wrong_model_{wrong_model_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {"name": "INMBSMHI001R000"}

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"name": "INMBSMHI001R000"}

    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_started"

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_RECONFIGURE
    assert flows[0]["context"]["entry_id"] == wrong_model_entry.entry_id
    flow_id = flows[0]["flow_id"]
    assert result["next_flow"] == [FlowType.CONFIG_FLOW, flow_id]
    # Removed once the entry sets up instead
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # The gateway of the entry turns out to answer on unit ID 2
    seed_single_unit(mock_connection.for_unit(2))

    @asynccontextmanager
    async def _get_temporary_unit(
        hass: HomeAssistant,
        params: ModbusSerialParams | ModbusTcpParams,
        unit_id: int,
    ) -> AsyncIterator[MockModbusUnit]:
        yield mock_connection.for_unit(unit_id)

    await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": "reconfigure_serial"}
    )
    with patch(
        "homeassistant.components.intesis_modbus.config_flow.async_get_temporary_unit",
        side_effect=_get_temporary_unit,
    ):
        reconfigured = await hass.config_entries.flow.async_configure(
            flow_id, {**MOCK_USER_INPUT, CONF_UNIT_ID: 2}
        )
    assert reconfigured["type"] is FlowResultType.ABORT
    assert reconfigured["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert wrong_model_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_repair_continues_in_the_reconfigure_flow_already_open(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    wrong_model_entry: MockConfigEntry,
) -> None:
    """The repair does not start a second reconfigure flow for the entry."""
    reconfigure = await wrong_model_entry.start_reconfigure_flow(hass)

    client = await hass_client()
    result = await start_repair_fix_flow(
        client, DOMAIN, f"wrong_model_{wrong_model_entry.entry_id}"
    )
    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.ABORT
    assert result["next_flow"] == [FlowType.CONFIG_FLOW, reconfigure["flow_id"]]
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


async def test_connection_in_use_issue_goes_when_the_entry_sets_up(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_connection: MockModbusConnection,
) -> None:
    """A connection in use with other settings is a repair that names them."""
    issue_id = f"device_in_use_{mock_config_entry.entry_id}"
    working = mock_get_unit.side_effect
    mock_get_unit.side_effect = ModbusDeviceInUseError(
        translation_domain="modbus",
        translation_key="device_in_use",
        translation_placeholders=IN_USE_PLACEHOLDERS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR

    placeholders = {"name": "INMBSMHI001R000", **IN_USE_PLACEHOLDERS}
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == placeholders
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["description_placeholders"] == placeholders

    mock_get_unit.side_effect = working
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_issue_goes_with_the_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    wrong_model_entry: MockConfigEntry,
) -> None:
    """Removing an entry that could not be set up removes its repair."""
    issue_id = f"wrong_model_{wrong_model_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    await hass.config_entries.async_remove(wrong_model_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_issue_is_hidden_while_the_entry_is_disabled(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    wrong_model_entry: MockConfigEntry,
) -> None:
    """Disabling an entry that could not be set up hides its repair."""
    issue = issue_registry.async_get_issue(
        DOMAIN, f"wrong_model_{wrong_model_entry.entry_id}"
    )
    assert issue is not None
    assert not issue_registry.async_is_hidden(issue)
    await hass.config_entries.async_set_disabled_by(
        wrong_model_entry.entry_id, ConfigEntryDisabler.USER
    )
    assert issue_registry.async_is_hidden(issue)
