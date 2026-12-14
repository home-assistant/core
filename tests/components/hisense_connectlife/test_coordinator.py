"""Test the Hisense ConnectLife coordinator."""

import logging
from unittest.mock import AsyncMock, MagicMock

from connectlife_cloud.exceptions import (
    ConnectLifeCloudAPIError,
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
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DEVICE_ID, PUID


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectLifeCloudConnectionError("offline"), UpdateFailedUnreachable),
        (ConnectLifeCloudAPIError("rejected"), UpdateFailed),
    ],
)
async def test_update_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    error: Exception,
    expected: type[Exception],
) -> None:
    """Test connection failures and other API errors use different update errors."""
    mock_config_entry.add_to_hass(hass)
    mock_api_client.async_get_devices = AsyncMock(side_effect=error)
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)
    with pytest.raises(expected) as err:
        await coordinator._async_update_data()
    assert type(err.value) is expected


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


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectLifeCloudAuthError("denied"), ConfigEntryAuthFailed),
        (ConnectLifeCloudConnectionError("offline"), HomeAssistantError),
    ],
)
async def test_control_device_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    error: Exception,
    expected: type[Exception],
) -> None:
    """Test control failures map to Home Assistant errors."""
    mock_config_entry.add_to_hass(hass)
    mock_api_client.async_control_device.side_effect = error
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)

    with pytest.raises(expected):
        await coordinator.async_control_device(PUID, {"t_power": "1"})


async def test_get_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    mock_device: MagicMock,
) -> None:
    """Test device lookup by id, puid, and a miss."""
    mock_config_entry.add_to_hass(hass)
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)

    assert coordinator.get_device(DEVICE_ID) is None

    coordinator.data = {DEVICE_ID: mock_device}
    assert coordinator.get_device(DEVICE_ID) is mock_device
    assert coordinator.get_device(PUID) is mock_device
    assert coordinator.get_device("missing") is None


async def test_unavailable_is_logged_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    mock_device: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test availability changes are logged once."""
    caplog.set_level(logging.INFO)
    mock_config_entry.add_to_hass(hass)
    coordinator = HisenseDataUpdateCoordinator(hass, mock_config_entry, mock_api_client)
    mock_device.is_online = True

    coordinator.async_set_updated_data({DEVICE_ID: mock_device})
    coordinator.async_set_updated_data({})
    coordinator.async_set_updated_data({})

    missing = [
        record
        for record in caplog.records
        if record.name.endswith("hisense_connectlife.coordinator")
        and "no longer reported" in record.message
    ]
    assert len(missing) == 1
    assert missing[0].levelno == logging.INFO

    caplog.clear()
    coordinator.async_set_updated_data({DEVICE_ID: mock_device})
    assert "available again" in caplog.text

    caplog.clear()
    mock_device.is_online = False
    coordinator.async_set_updated_data({DEVICE_ID: mock_device})
    coordinator.async_set_updated_data({DEVICE_ID: mock_device})

    offline = [
        record
        for record in caplog.records
        if record.name.endswith("hisense_connectlife.coordinator")
        and "offline" in record.message
    ]
    assert len(offline) == 1
    assert offline[0].levelno == logging.INFO
