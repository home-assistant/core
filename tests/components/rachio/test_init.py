"""Tests for the Rachio integration setup."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant


async def _setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the config entry with the webhook helpers patched."""
    config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.rachio.async_get_or_create_registered_webhook_id_and_url",
            return_value="http://example.com/webhook",
        ),
        patch("homeassistant.components.rachio.async_register_webhook"),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


async def test_setup_authentication_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_rachio: MagicMock,
) -> None:
    """Test setup fails and starts reauth when the API key is rejected."""
    mock_rachio.person.info.return_value = ({"status": 401}, {})

    await _setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "Authentication with the Rachio API failed"
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_setup_no_devices_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_rachio: MagicMock,
) -> None:
    """Test setup fails when the account has no devices."""
    mock_rachio.valve.list_base_stations.return_value = (
        {"status": 200},
        {"baseStations": []},
    )

    await _setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "No Rachio devices found in the account"


@pytest.mark.parametrize(
    "mock_rachio", [[{"id": "shared-id", "name": "Shared Controller"}]], indirect=True
)
async def test_setup_does_not_log_personal_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_rachio: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup does not log the webhook URL or the account username."""
    mock_rachio.notification.get_device_webhook.return_value = (
        {"status": 412},
        {"code": "7", "error": "Permission denied"},
    )

    await _setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Not adding controller 'Shared Controller'" in caplog.text
    assert "http://example.com/webhook" not in caplog.text
    assert "testuser" not in caplog.text
