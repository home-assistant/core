"""Test honeywell setup process."""

from datetime import timedelta
from unittest.mock import MagicMock, create_autospec, patch

from aiohttp.client_exceptions import ClientConnectionError
import aiosomecomfort
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.honeywell import (
    DATA_NULL_COOKIE_SINCE,
    NULL_COOKIE_REPAIR_DELAY,
)
from homeassistant.components.honeywell.const import (
    CONF_COOL_AWAY_TEMPERATURE,
    CONF_HEAT_AWAY_TEMPERATURE,
    DOMAIN,
)
from homeassistant.components.honeywell.repairs import ISSUE_NULL_COOKIE
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from . import init_integration

MIGRATE_OPTIONS_KEYS = {CONF_COOL_AWAY_TEMPERATURE, CONF_HEAT_AWAY_TEMPERATURE}


@patch("homeassistant.components.honeywell.UPDATE_LOOP_SLEEP_TIME", 0)
async def test_setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Initialize the config entry."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert (
        hass.states.async_entity_ids_count() == 4
    )  # 1 climate entity; 2 sensor entities


@patch("homeassistant.components.honeywell.UPDATE_LOOP_SLEEP_TIME", 0)
async def test_setup_multiple_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, config_entry2: MockConfigEntry
) -> None:
    """Initialize the config entry."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    config_entry2.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry2.entry_id)
    await hass.async_block_till_done()
    assert config_entry2.state is ConfigEntryState.LOADED


async def test_setup_multiple_thermostats(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    location: MagicMock,
    another_device: MagicMock,
) -> None:
    """Test that the config form is shown."""
    location.devices_by_id[another_device.deviceid] = another_device
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert (
        hass.states.async_entity_ids_count() == 8
    )  # 2 climate entities; 4 sensor entities; 2 switch entities


async def test_setup_multiple_thermostats_with_same_deviceid(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    config_entry: MockConfigEntry,
    device: MagicMock,
    client: MagicMock,
) -> None:
    """Test Honeywell TCC API returning duplicate device IDs."""
    mock_location2 = create_autospec(aiosomecomfort.Location, instance=True)
    mock_location2.locationid.return_value = "location2"
    mock_location2.devices_by_id = {device.deviceid: device}
    client.locations_by_id["location2"] = mock_location2
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert (
        hass.states.async_entity_ids_count() == 4
    )  # 1 climate entity; 2 sensor entities; 1 switch enitiy
    assert "Platform honeywell does not generate unique IDs" not in caplog.text


async def test_away_temps_migration(hass: HomeAssistant) -> None:
    """Test away temps migrate to config options."""
    legacy_config = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "fake",
            CONF_PASSWORD: "user",
            CONF_COOL_AWAY_TEMPERATURE: 1,
            CONF_HEAT_AWAY_TEMPERATURE: 2,
        },
        options={},
    )

    legacy_config.add_to_hass(hass)
    await hass.config_entries.async_setup(legacy_config.entry_id)
    await hass.async_block_till_done()
    assert legacy_config.options == {
        CONF_COOL_AWAY_TEMPERATURE: 1,
        CONF_HEAT_AWAY_TEMPERATURE: 2,
    }


async def test_login_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test login errors from API."""
    client.login.side_effect = aiosomecomfort.AuthError
    await init_integration(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"
        )
        is None
    )


async def test_null_cookie_error_retries_and_recovers(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test transient null-cookie errors retry without triggering reauth or repairs."""
    issue_id = f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"
    client.login.side_effect = aiosomecomfort.NullCookieError
    await init_integration(hass, config_entry)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # Still below the 10-minute threshold: keep retrying with no repair issue.
    freezer.tick(NULL_COOKIE_REPAIR_DELAY - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # Service recovers on the next retry.
    client.login.side_effect = None
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert config_entry.entry_id not in hass.data[DATA_NULL_COOKIE_SINCE]


async def test_null_cookie_error_creates_and_clears_repair_issue(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test persistent null-cookie errors create a repair issue after 10 minutes."""
    issue_id = f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"
    client.login.side_effect = aiosomecomfort.NullCookieError
    await init_integration(hass, config_entry)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    freezer.tick(NULL_COOKIE_REPAIR_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable is True
    assert issue.is_persistent is False
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.config_entry_id == config_entry.entry_id
    assert issue.translation_key == ISSUE_NULL_COOKIE
    assert issue.translation_placeholders == {"name": config_entry.title}

    # Once login succeeds, the repair issue and failure timer are cleared.
    client.login.side_effect = None
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert config_entry.entry_id not in hass.data[DATA_NULL_COOKIE_SINCE]

    # A future transient null cookie starts a fresh 10-minute window.
    client.login.side_effect = aiosomecomfort.NullCookieError
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_null_cookie_cleared_when_login_succeeds_but_discover_times_out(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test login success clears the repair and timer even if discover times out."""
    issue_id = f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"
    client.login.side_effect = aiosomecomfort.NullCookieError
    await init_integration(hass, config_entry)

    freezer.tick(NULL_COOKIE_REPAIR_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert config_entry.entry_id in hass.data[DATA_NULL_COOKIE_SINCE]
    await config_entry.start_reauth_flow(hass)
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1

    # Sign-in succeeds, but discovery times out.
    client.login.side_effect = None
    client.discover.side_effect = TimeoutError
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert config_entry.entry_id not in hass.data[DATA_NULL_COOKIE_SINCE]
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    # A later null-cookie failure must start a fresh 10-minute window.
    client.login.side_effect = aiosomecomfort.NullCookieError
    client.discover.side_effect = None
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert config_entry.entry_id in hass.data[DATA_NULL_COOKIE_SINCE]

    freezer.tick(NULL_COOKIE_REPAIR_DELAY - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


async def test_null_cookie_issue_cleared_on_auth_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test plain AuthError clears the null-cookie repair issue and starts reauth."""
    issue_id = f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"
    client.login.side_effect = aiosomecomfort.NullCookieError
    await init_integration(hass, config_entry)

    freezer.tick(NULL_COOKIE_REPAIR_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    client.login.side_effect = aiosomecomfort.AuthError
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert config_entry.entry_id not in hass.data[DATA_NULL_COOKIE_SINCE]
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_null_cookie_state_cleaned_on_entry_remove(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test removing a config entry cleans up null-cookie tracking and repair issue."""
    issue_id = f"{ISSUE_NULL_COOKIE}_{config_entry.entry_id}"
    client.login.side_effect = aiosomecomfort.NullCookieError
    await init_integration(hass, config_entry)

    freezer.tick(NULL_COOKIE_REPAIR_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert config_entry.entry_id in hass.data[DATA_NULL_COOKIE_SINCE]

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert config_entry.entry_id not in hass.data[DATA_NULL_COOKIE_SINCE]


@pytest.mark.parametrize(
    "the_error",
    [
        aiosomecomfort.ConnectionError,
        aiosomecomfort.device.ConnectionTimeout,
        aiosomecomfort.device.SomeComfortError,
        ClientConnectionError,
    ],
)
async def test_connection_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MagicMock,
    the_error: Exception,
) -> None:
    """Test Connection errors from API."""
    client.login.side_effect = the_error
    await init_integration(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_no_devices(
    hass: HomeAssistant, client: MagicMock, config_entry: MagicMock
) -> None:
    """Test no devices from API."""
    client.locations_by_id = {}
    await init_integration(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.reason == "No Honeywell devices found"


async def test_remove_stale_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    location: MagicMock,
    another_device: MagicMock,
    client: MagicMock,
) -> None:
    """Test that the stale device is removed."""
    location.devices_by_id[another_device.deviceid] = another_device

    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.async_entity_ids_count() == 8

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    assert len(device_entries) == 2
    assert any((DOMAIN, 1234567) in device.identifiers for device in device_entries)
    assert any((DOMAIN, 7654321) in device.identifiers for device in device_entries)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    del location.devices_by_id[another_device.deviceid]

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    assert (
        hass.states.async_entity_ids_count() == 4
    )  # 1 climate entities; 2 sensor entities; 1 switch entity

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    assert len(device_entries) == 1
    assert any((DOMAIN, 1234567) in device.identifiers for device in device_entries)
    assert not any((DOMAIN, 7654321) in device.identifiers for device in device_entries)
