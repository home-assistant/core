"""Tests for the VARTA integration setup."""

from unittest.mock import AsyncMock

from pytest_homeassistant.common import MockConfigEntry
from pyvartapulseneo import VartaConnectionError

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_varta_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting up and unloading an entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_varta_client.close.assert_awaited()


async def test_setup_retry(
    hass: HomeAssistant,
    mock_varta_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that setup is retried when the battery is unreachable."""
    mock_varta_client.read.side_effect = VartaConnectionError("unreachable")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
