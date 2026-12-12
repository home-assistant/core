"""Tests for the Palazzetti integration."""

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pypalazzetti.exceptions import CommunicationError, ValidationError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.palazzetti.const import DOMAIN, SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import setup_integration


async def test_load_unload_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
) -> None:
    """Test the Palazzetti configuration entry loading/unloading."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
    snapshot: SnapshotAssertion,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the device information."""
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device == snapshot


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(CommunicationError, id="communication_error"),
        pytest.param(ValidationError, id="validation_error"),
    ],
)
async def test_setup_entry_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
    exception: type[Exception],
) -> None:
    """Test setup entry failure when coordinator raises an exception."""
    mock_palazzetti_client.connect.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_domain == DOMAIN
    assert mock_config_entry.error_reason_translation_key == "cannot_connect"


async def test_setup_entry_connect_false(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
) -> None:
    """Test setup entry failure when connect returns False."""
    mock_palazzetti_client.connect.return_value = False

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_domain == DOMAIN
    assert mock_config_entry.error_reason_translation_key == "cannot_connect"


async def test_setup_entry_update_false(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
) -> None:
    """Test setup entry failure when update_telemetry returns False."""
    mock_palazzetti_client.update_telemetry.return_value = False

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_domain == DOMAIN
    assert mock_config_entry.error_reason_translation_key == "cannot_connect"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(CommunicationError, id="communication_error"),
        pytest.param(ValidationError, id="validation_error"),
    ],
)
async def test_update_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    exception: type[Exception],
) -> None:
    """Test coordinator update failure on exception."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    mock_palazzetti_client.update_telemetry.side_effect = exception
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("climate.stove").state == STATE_UNAVAILABLE
    coordinator = mock_config_entry.runtime_data
    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_domain == DOMAIN
    assert coordinator.last_exception.translation_key == "cannot_connect"


async def test_update_telemetry_false(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_palazzetti_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator update failure when update_telemetry returns False."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    mock_palazzetti_client.update_telemetry.return_value = False
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("climate.stove").state == STATE_UNAVAILABLE
    coordinator = mock_config_entry.runtime_data
    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_domain == DOMAIN
    assert coordinator.last_exception.translation_key == "cannot_connect"
