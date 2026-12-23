"""Test the Honeywell repairs."""

from datetime import timedelta
from unittest.mock import MagicMock

import aiosomecomfort
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.honeywell import NULL_COOKIE_REPAIR_DELAY
from homeassistant.components.honeywell.const import DOMAIN
from homeassistant.components.honeywell.repairs import ISSUE_NULL_COOKIE
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN, FlowType
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import init_integration


@pytest.fixture(autouse=True)
async def setup_repairs(hass: HomeAssistant) -> None:
    """Set up the repairs integration."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})


async def _trigger_null_cookie_issue(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> str:
    """Trigger persistent null-cookie failures so the repair issue is created."""
    client.login.side_effect = aiosomecomfort.NullCookieError
    await init_integration(hass, config_entry)
    freezer.tick(NULL_COOKIE_REPAIR_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    return f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"


async def test_null_cookie_repair_starts_new_reauth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that the repair flow starts reauth and clears the issue once setup succeeds."""
    issue_id = await _trigger_null_cookie_issue(hass, client, config_entry, freezer)

    http_client = await hass_client()
    result = await start_repair_fix_flow(http_client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(http_client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_started"

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == config_entry.entry_id
    assert result["next_flow"] == [FlowType.CONFIG_FLOW, flows[0]["flow_id"]]
    # Issue remains until setup actually succeeds.
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Completing reauth reloads the entry and removes the repair issue.
    client.login.side_effect = None
    reauth_result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"],
        {CONF_USERNAME: "fake", CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert reauth_result["type"] is FlowResultType.ABORT
    assert reauth_result["reason"] == "reauth_successful"
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_null_cookie_repair_reuses_existing_reauth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that the repair flow reuses an already active reauth flow."""
    issue_id = await _trigger_null_cookie_issue(hass, client, config_entry, freezer)
    reauth_result = await config_entry.start_reauth_flow(hass)

    http_client = await hass_client()
    result = await start_repair_fix_flow(http_client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(http_client, result["flow_id"], json={})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_started"
    assert result["next_flow"] == [FlowType.CONFIG_FLOW, reauth_result["flow_id"]]
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


async def test_null_cookie_recovery_aborts_pending_reauth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test background setup recovery aborts a pending reauth flow started via repair."""
    issue_id = await _trigger_null_cookie_issue(hass, client, config_entry, freezer)

    http_client = await hass_client()
    result = await start_repair_fix_flow(http_client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(http_client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_started"

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Service recovers on a background retry before credentials are submitted.
    client.login.side_effect = None
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_null_cookie_auth_error_keeps_issue_while_reauth_pending(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test AuthError on retry keeps the repair issue while reauth is pending."""
    issue_id = await _trigger_null_cookie_issue(hass, client, config_entry, freezer)

    http_client = await hass_client()
    result = await start_repair_fix_flow(http_client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(http_client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_started"

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    flow_id = flows[0]["flow_id"]
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # A background retry hitting AuthError must keep the repair issue while reauth is open.
    client.login.side_effect = aiosomecomfort.AuthError
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    active_flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(active_flows) == 1
    assert active_flows[0]["flow_id"] == flow_id

    # Completing reauth reloads the entry and clears the repair issue.
    client.login.side_effect = None
    reauth_result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_USERNAME: "fake", CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert reauth_result["type"] is FlowResultType.ABORT
    assert reauth_result["reason"] == "reauth_successful"
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
