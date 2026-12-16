"""Test FortiOS legacy migration and authentication failures."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from aiofortiosapi import FortiOSAuthenticationError, FortiOSConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.fortios.client import FortiOSDevice, UnsupportedVersion
from homeassistant.components.fortios.const import DOMAIN
from homeassistant.components.fortios.device_tracker import (
    PLATFORM_SCHEMA,
    async_get_scanner,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PLATFORM, STATE_HOME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component

from .conftest import MAC, SERIAL, USER_INPUT


@pytest.mark.parametrize("failure_method", ["connect", "update"])
async def test_auth_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    failure_method: str,
) -> None:
    """Invalid authentication requests a replacement token."""
    getattr(mock_client, failure_method).side_effect = FortiOSAuthenticationError
    mock_config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        hass.config_entries.flow.async_progress()[0]["context"]["source"]
        == SOURCE_REAUTH
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unsupported_firmware_and_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Show the firmware requirement without retrying, then recover after an upgrade."""
    mock_config_entry.add_to_hass(hass)
    mock_client.connect.side_effect = UnsupportedVersion
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "unsupported_version"
    translations = await async_get_translations(hass, "en", "exceptions", {DOMAIN})
    assert translations["component.fortios.exceptions.unsupported_version.message"] == (
        "FortiOS 6.4.3 or newer is required"
    )
    mock_client.update.assert_not_called()
    assert hass.states.async_all("device_tracker") == []
    assert hass.config_entries.flow.async_progress() == []

    mock_client.connect.side_effect = None
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("device_tracker.phone").state == STATE_HOME


@pytest.mark.parametrize(
    "exception",
    [FortiOSAuthenticationError(), FortiOSConnectionError(), UnsupportedVersion()],
)
async def test_legacy_setup_failure(
    hass: HomeAssistant,
    mock_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    exception: Exception,
) -> None:
    """Report the migration repair even when the legacy connection fails."""
    mock_client.connect.side_effect = exception
    config = PLATFORM_SCHEMA({CONF_PLATFORM: DOMAIN} | USER_INPUT)
    assert await async_get_scanner(hass, {"device_tracker": config}) is None
    issue = issue_registry.async_get_issue(DOMAIN, "legacy_migration")
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.breaks_in_ha_version == "2027.5.0"
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_legacy_scanner(
    hass: HomeAssistant, mock_client: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """Keep the legacy scanner functional without creating a config entry."""
    config = PLATFORM_SCHEMA({CONF_PLATFORM: DOMAIN} | USER_INPUT)
    scanner = await async_get_scanner(hass, {"device_tracker": config})
    assert scanner is not None
    offline_mac = "11:22:33:44:55:66"
    mock_client.update.return_value[offline_mac] = FortiOSDevice(
        offline_mac, "offline", False
    )
    assert await scanner.async_scan_devices() == [MAC]
    assert await scanner.async_get_device_name(MAC) == "phone"
    assert await scanner.async_get_device_name("unknown") is None
    assert await scanner.async_get_extra_attributes(MAC) == {}
    mock_client.update.side_effect = FortiOSConnectionError
    assert await scanner.async_scan_devices() == []
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert issue_registry.async_get_issue(DOMAIN, "legacy_migration") is not None
    translations = await async_get_translations(hass, "en", "issues", {DOMAIN})
    message = translations["component.fortios.issues.legacy_migration.description"]
    assert "Restart Home Assistant" in message
    assert "known_devices.yaml" in message


@pytest.mark.usefixtures("mock_device_tracker_conf")
async def test_legacy_platform_setup(
    hass: HomeAssistant, mock_client: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """YAML setup continues polling and does not import a config entry."""
    assert await async_setup_component(
        hass, "device_tracker", {"device_tracker": {CONF_PLATFORM: DOMAIN} | USER_INPUT}
    )
    await hass.async_block_till_done()
    mock_client.update.assert_awaited()
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert issue_registry.async_get_issue(DOMAIN, "legacy_migration") is not None


@pytest.mark.usefixtures("mock_device_tracker_conf")
async def test_config_entry_does_not_load_legacy_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Config entry setup does not load the legacy known-devices file."""
    assert await async_setup_component(hass, "device_tracker", {})
    await hass.async_block_till_done()
    with patch(
        "homeassistant.components.device_tracker.legacy.async_load_config"
    ) as load_config:
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    load_config.assert_not_called()
    assert issue_registry.async_get_issue(DOMAIN, "legacy_migration") is None


async def test_unload_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Report failed platform unload without discarding runtime data."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=False,
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD


async def test_fixed_polling_interval(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ignore a scan interval stored by an earlier migration implementation."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data=mock_config_entry.data | {"scan_interval": 60}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_client.update.call_count == 1
    freezer.tick(timedelta(seconds=12))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_client.update.call_count == 2


async def test_setup_serial_mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Reject a different FortiGate before polling, and allow recovery."""
    mock_config_entry.add_to_hass(hass)
    mock_client.connect.return_value = "FGT654321"
    mock_client.serial = "FGT654321"
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "unique_id_mismatch"
    assert mock_config_entry.unique_id == SERIAL
    assert mock_config_entry.data == USER_INPUT
    assert hass.states.async_all("device_tracker") == []
    assert hass.config_entries.flow.async_progress() == []
    mock_client.update.assert_not_called()

    mock_client.connect.return_value = SERIAL
    mock_client.serial = SERIAL
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.update.assert_called_once()

