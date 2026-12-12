"""Tests for repairs of AVM FRITZ!Box Tools."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.fritz.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import wifi_services_with_ssids
from .const import (
    GUEST_WIFI_ISSUE_ID,
    MOCK_USER_DATA,
    NEW_GUEST_WIFI_UNIQUE_ID,
    OLD_GUEST_WIFI_UNIQUE_ID,
)


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_wifi_switch_unique_id_conflict_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fc_class_mock: MagicMock,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair flow removes the conflicting entity and migrates the old one."""
    assert await async_setup_component(hass, "repairs", {})
    fc_class_mock.return_value.override_services(
        wifi_services_with_ssids("Main WiFi", "Guest WiFi")
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    old_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=OLD_GUEST_WIFI_UNIQUE_ID,
        config_entry=entry,
        disabled_by=None,
    )
    conflicting_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=NEW_GUEST_WIFI_UNIQUE_ID,
        config_entry=entry,
        disabled_by=None,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, GUEST_WIFI_ISSUE_ID)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, GUEST_WIFI_ISSUE_ID)
    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {
        "entity_id": old_entity.entity_id,
        "conflict_entity_id": conflicting_entity.entity_id,
    }

    data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(conflicting_entity.entity_id) is None
    assert (old_entry := entity_registry.async_get(old_entity.entity_id))
    assert old_entry.unique_id == NEW_GUEST_WIFI_UNIQUE_ID
    assert (state := hass.states.get(old_entity.entity_id))
    assert state.state == STATE_ON
    assert issue_registry.async_get_issue(DOMAIN, GUEST_WIFI_ISSUE_ID) is None
