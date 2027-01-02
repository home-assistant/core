"""Tests for the Alexa Devices coordinator."""

from unittest.mock import AsyncMock

from aioamazondevices.exceptions import (
    CannotAuthenticate,
    CannotConnect,
    CannotRetrieveData,
    NoOnlineDevicesError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.alexa_devices.const import DOMAIN
from homeassistant.components.alexa_devices.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from . import setup_integration
from .const import (
    TEST_DEVICE_1,
    TEST_DEVICE_1_SN,
    TEST_DEVICE_2,
    TEST_DEVICE_2_SN,
    TEST_NOTIFICATIONS,
)

SYNC_METHODS = ["sync_dnd_state", "sync_media_state", "sync_notifications"]

ENTITY_ID_CONNECTIVITY = "binary_sensor.echo_test_connectivity"
ENTITY_ID_DEFAULT_DEVICE = "select.fake_email_gmail_com_default_device"
ENTITY_ID_DND = "switch.echo_test_do_not_disturb"


async def test_coordinator_stale_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator data update removes stale Alexa devices."""

    entity_id_0 = "binary_sensor.echo_test_connectivity"
    entity_id_1 = "binary_sensor.echo_test_2_connectivity"

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
        TEST_DEVICE_2_SN: TEST_DEVICE_2,
    }

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(entity_id_0))
    assert state.state == STATE_ON
    assert (state := hass.states.get(entity_id_1))
    assert state.state == STATE_ON

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
    }

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id_0))
    assert state.state == STATE_ON

    # Entity is removed
    assert not hass.states.get(entity_id_1)


async def test_coordinator_stale_device_clears_dnd_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a removed device's DND state does not linger after resync."""
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
        TEST_DEVICE_2_SN: TEST_DEVICE_2,
    }

    await setup_integration(hass, mock_config_entry)

    coordinator = mock_config_entry.runtime_data
    assert TEST_DEVICE_2_SN in coordinator.dnd_states

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
    }

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert TEST_DEVICE_2_SN not in coordinator.dnd_states


async def test_coordinator_load_previous_devices_from_registry(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test coordinator preloads previous devices from registry excluding services."""
    mock_config_entry.add_to_hass(hass)

    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
        name="Echo Test",
        manufacturer="Amazon",
        model="Echo Dot",
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, mock_config_entry.entry_id)},
        name=mock_config_entry.title,
        manufacturer="Amazon",
        model="Echo Dot",
        entry_type=dr.DeviceEntryType.SERVICE,
    )

    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    assert coordinator.previous_devices == {TEST_DEVICE_1_SN}


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        pytest.param(
            CannotConnect,
            ConfigEntryState.SETUP_RETRY,
            id="cannot_connect",
        ),
        pytest.param(
            CannotRetrieveData,
            ConfigEntryState.SETUP_RETRY,
            id="cannot_retrieve_data",
        ),
        pytest.param(
            CannotAuthenticate,
            ConfigEntryState.SETUP_ERROR,
            id="cannot_authenticate",
        ),
        pytest.param(
            ValueError,
            ConfigEntryState.SETUP_RETRY,
            id="value_error",
        ),
    ],
)
async def test_async_update_data_errors(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    expected_state: ConfigEntryState,
) -> None:
    """Test _async_update_data error handling."""
    mock_amazon_devices_client.get_devices_data.side_effect = side_effect

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        pytest.param(
            CannotAuthenticate,
            ConfigEntryState.SETUP_ERROR,
            id="cannot_authenticate",
        ),
        pytest.param(
            CannotConnect,
            ConfigEntryState.LOADED,
            id="cannot_connect",
        ),
        pytest.param(
            CannotRetrieveData,
            ConfigEntryState.LOADED,
            id="cannot_retrieve_data",
        ),
    ],
)
async def test_sync_history_state_error(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    expected_state: ConfigEntryState,
) -> None:
    """Test sync_history_state error handling does not block setup."""
    mock_amazon_devices_client.sync_history_state.side_effect = side_effect

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize("method_name", SYNC_METHODS)
@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        pytest.param(
            CannotAuthenticate,
            ConfigEntryState.SETUP_ERROR,
            id="cannot_authenticate",
        ),
        pytest.param(
            CannotConnect,
            ConfigEntryState.LOADED,
            id="cannot_connect",
        ),
        pytest.param(
            TimeoutError,
            ConfigEntryState.LOADED,
            id="timeout_error",
        ),
        pytest.param(
            CannotRetrieveData,
            ConfigEntryState.LOADED,
            id="cannot_retrieve_data",
        ),
        pytest.param(
            ValueError,
            ConfigEntryState.LOADED,
            id="value_error",
        ),
    ],
)
async def test_sync_state_error(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    method_name: str,
    side_effect: type[Exception],
    expected_state: ConfigEntryState,
) -> None:
    """Test setup state when a sync method raises during setup."""
    getattr(mock_amazon_devices_client, method_name).side_effect = side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize("method_name", SYNC_METHODS)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            CannotConnect("429 - Too Many Requests"),
            id="http_429_too_many_requests",
        ),
        pytest.param(
            CannotRetrieveData("503 - Service Unavailable"),
            id="http_503_service_unavailable",
        ),
    ],
)
async def test_device_state_sync_failure_logged_on_first_refresh(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    method_name: str,
    error: Exception,
) -> None:
    """Test a failing sync on first refresh is logged but does not block setup."""
    getattr(mock_amazon_devices_client, method_name).side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert f"Sync failed for {method_name}:" in caplog.text
    assert str(error) in caplog.text
    assert (
        "Data may be missing or incomplete until updates are pushed by Amazon"
        in caplog.text
    )
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("method_name", SYNC_METHODS)
async def test_device_state_sync_on_device_list_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    method_name: str,
) -> None:
    """Test per-device state is synced on setup and resynced when a device is added."""
    sync_mock: AsyncMock = getattr(mock_amazon_devices_client, method_name)
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
    }

    await setup_integration(hass, mock_config_entry)

    sync_mock.assert_awaited_once()

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
        TEST_DEVICE_2_SN: TEST_DEVICE_2,
    }

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert sync_mock.await_count == 2

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Device list unchanged: no additional resync
    assert sync_mock.await_count == 2


async def test_initial_notification_sync_populates_cache(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the initial notification sync populates the coordinator cache."""
    await setup_integration(hass, mock_config_entry)

    mock_amazon_devices_client.on_notification_event.append.assert_called_once()
    assert mock_config_entry.runtime_data.notifications == TEST_NOTIFICATIONS


async def test_setup_without_online_devices(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup loads without entities and raises a repair issue."""
    issue_id = f"no_online_devices_{mock_config_entry.entry_id}"
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
    )
    mock_amazon_devices_client.get_devices_data.side_effect = NoOnlineDevicesError(1)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "1 devices found, none online" in caplog.text
    assert "Traceback" not in caplog.text
    assert not hass.states.get(ENTITY_ID_CONNECTIVITY)
    assert (state := hass.states.get(ENTITY_ID_DEFAULT_DEVICE))
    assert state.state == STATE_UNKNOWN
    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.translation_placeholders == {"count": "1"}
    # Offline devices are not removed as stale
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_1_SN), mock_config_entry.entry_id
    )

    # Still offline: the outage is not logged again
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert caplog.text.count("1 devices found, none online") == 1
    assert "is unavailable" not in caplog.text
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    mock_amazon_devices_client.get_devices_data.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert caplog.text.count("Alexa devices are back online") == 1
    assert (state := hass.states.get(ENTITY_ID_CONNECTIVITY))
    assert state.state == STATE_ON
    assert (state := hass.states.get(ENTITY_ID_DEFAULT_DEVICE))
    assert state.state == TEST_DEVICE_1.account_name
    assert (state := hass.states.get(ENTITY_ID_DND))
    assert state.state == STATE_OFF
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_no_online_devices_at_runtime(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test devices going offline at runtime keep polling without a repair issue."""
    await setup_integration(hass, mock_config_entry)

    mock_amazon_devices_client.get_devices_data.side_effect = NoOnlineDevicesError(1)
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (state := hass.states.get(ENTITY_ID_CONNECTIVITY))
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("1 devices found, none online") == 1
    assert "Traceback" not in caplog.text
    assert not issue_registry.async_get_issue(
        DOMAIN, f"no_online_devices_{mock_config_entry.entry_id}"
    )

    mock_amazon_devices_client.get_devices_data.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID_CONNECTIVITY))
    assert state.state == STATE_ON


async def test_remove_entry_deletes_issue(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test removing the entry deletes its repair issue."""
    mock_amazon_devices_client.get_devices_data.side_effect = NoOnlineDevicesError(1)
    await setup_integration(hass, mock_config_entry)
    issue_id = f"no_online_devices_{mock_config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
