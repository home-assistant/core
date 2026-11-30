"""Tests for the Open ERZ integration setup."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import set_api_failure


async def test_load_unload(
    hass: HomeAssistant,
    mock_openerz_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test loading and unloading the config entry."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize("failure", ["connection_error", "response_error"])
async def test_setup_retry(
    hass: HomeAssistant,
    mock_openerz_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    failure: str,
) -> None:
    """Test setup is retried when the API cannot be reached."""
    set_api_failure(mock_openerz_client, failure)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
