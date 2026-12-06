"""Test the Hisense ConnectLife coordinator."""

from unittest.mock import AsyncMock, MagicMock

from connectlife_cloud.exceptions import (
    ConnectLifeCloudAuthError,
    ConnectLifeCloudConnectionError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.hisense_connectlife.coordinator import (
    HisenseDataUpdateCoordinator,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed


async def test_update_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test that API errors become UpdateFailed."""
    mock_config_entry.add_to_hass(hass)
    mock_api_client.async_get_devices = AsyncMock(
        side_effect=ConnectLifeCloudConnectionError("offline")
    )
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_update_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test that auth errors become ConfigEntryAuthFailed."""
    mock_config_entry.add_to_hass(hass)
    mock_api_client.async_get_devices = AsyncMock(
        side_effect=ConnectLifeCloudAuthError("denied")
    )
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_websocket_failure_does_not_fail_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """WebSocket failures should not prevent polling."""
    mock_api_client.async_setup_websocket = AsyncMock(
        side_effect=ConnectLifeCloudConnectionError("ws failed")
    )
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_handle_ws_message(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    mock_device: MagicMock,
) -> None:
    """Test WebSocket messages update coordinator data."""
    mock_config_entry.add_to_hass(hass)
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)
    coordinator.async_set_updated_data = MagicMock()

    coordinator._handle_ws_message({"msgTypeCode": "status_devicestatus"})

    mock_api_client.apply_websocket_message.assert_called_once()
    coordinator.async_set_updated_data.assert_called_once_with(mock_api_client.devices)
