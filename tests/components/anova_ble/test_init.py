"""Test setting up and unloading the Anova BLE integration."""

from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.anova_ble.client import AnovaBLEError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration


async def test_setup_and_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test unloading closes the connection."""
    assert config_entry.state is ConfigEntryState.LOADED
    mock_anova.async_disconnect.reset_mock()

    await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    mock_anova.async_disconnect.assert_awaited_once()


async def test_setup_device_not_found(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test setup is retried when the cooker has not been seen."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_anova.async_get_state.assert_not_called()


async def test_setup_first_poll_fails(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test setup is retried when the cooker does not answer."""
    mock_anova.async_get_state.side_effect = AnovaBLEError("boom")
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
