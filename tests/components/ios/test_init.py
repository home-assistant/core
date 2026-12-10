"""Tests for the Home Assistant iOS integration."""

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ios import DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component


async def test_integration_removed_repair_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the repair issue is kept while an entry is loaded and deleted on removal."""
    config_entry_1 = MockConfigEntry(title="Example 1", domain=DOMAIN)
    config_entry_1.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry_1.entry_id)
    await hass.async_block_till_done()
    assert config_entry_1.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)

    config_entry_2 = MockConfigEntry(title="Example 2", domain=DOMAIN)
    config_entry_2.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry_2.entry_id)
    await hass.async_block_till_done()
    assert config_entry_2.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(config_entry_1.entry_id)
    await hass.async_block_till_done()
    assert config_entry_1.state is ConfigEntryState.NOT_LOADED
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)

    await hass.config_entries.async_remove(config_entry_2.entry_id)
    await hass.async_block_till_done()
    assert config_entry_2.state is ConfigEntryState.NOT_LOADED
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN) is None


async def test_yaml_repair_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the repair issue is created when YAML configuration is present."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)


async def test_repair_issue_kept_for_yaml_after_entry_removal(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test removing the last entry keeps the repair issue while YAML is configured."""
    config_entry = MockConfigEntry(title="Example", domain=DOMAIN)
    config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)


async def test_repair_issue_kept_for_disabled_entry_after_entry_removal(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test removing the last loaded entry keeps the repair issue for a disabled entry."""
    config_entry = MockConfigEntry(title="Example", domain=DOMAIN)
    config_entry.add_to_hass(hass)
    disabled_entry = MockConfigEntry(
        title="Disabled", domain=DOMAIN, disabled_by=ConfigEntryDisabler.USER
    )
    disabled_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, DOMAIN)


async def test_no_repair_issue_without_configuration(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test no repair issue is created without YAML configuration or entries."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, DOMAIN) is None
