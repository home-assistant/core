"""Tests for the Bluetooth LE tracker migration guide."""

import pytest
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.bluetooth_le_tracker.const import DOMAIN
from homeassistant.components.bluetooth_le_tracker.repairs import async_create_fix_flow
from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.legacy import CONF_TRACK_NEW
from homeassistant.const import CONF_PLATFORM
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component


async def test_unknown_issue(hass: HomeAssistant) -> None:
    """Reject repair issues that are not supported."""
    with pytest.raises(ValueError, match="Unknown repair issue: unknown"):
        await async_create_fix_flow(hass, "unknown", None)


@pytest.mark.usefixtures("mock_device_tracker_conf")
async def test_migration_guide(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Guide the user without claiming that the legacy configuration was removed."""
    assert await async_setup_component(hass, "repairs", {})
    assert await async_setup_component(
        hass,
        DEVICE_TRACKER_DOMAIN,
        {DEVICE_TRACKER_DOMAIN: {CONF_PLATFORM: DOMAIN, CONF_TRACK_NEW: True}},
    )
    await hass.async_block_till_done()

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, "deprecated_yaml")
    assert result["type"] == "form"
    assert result["step_id"] == "prepare"

    result = await process_repair_fix_flow(client, result["flow_id"], {})
    assert result["type"] == "abort"
    assert result["reason"] == "migration_actions"
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")
    assert not hass.config_entries.async_entries(DOMAIN)
