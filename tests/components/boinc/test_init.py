"""Test the BOINC integration setup."""

from unittest.mock import MagicMock

from aioboinc import BOINCAuthError, BOINCConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


async def test_load_unload_entry(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_boinc_client: MagicMock,
) -> None:
    """Test loading and unloading the config entry."""
    assert init_integration.state is ConfigEntryState.LOADED
    mock_boinc_client.connect.assert_called_once()
    mock_boinc_client.authorize.assert_called_once()

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert init_integration.state is ConfigEntryState.NOT_LOADED
    mock_boinc_client.close.assert_called_once()


@pytest.mark.parametrize(
    ("method", "side_effect"),
    [
        pytest.param("connect", BOINCConnectionError, id="cannot_connect"),
        pytest.param("authorize", BOINCAuthError, id="invalid_auth"),
        pytest.param("get_host_info", BOINCConnectionError, id="host_info"),
        pytest.param("get_cc_status", BOINCAuthError, id="update_invalid_auth"),
        pytest.param("get_results", BOINCConnectionError, id="update_cannot_connect"),
    ],
)
async def test_setup_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_boinc_client: MagicMock,
    method: str,
    side_effect: type[Exception],
) -> None:
    """Test the config entry is retried when the BOINC client fails."""
    getattr(mock_boinc_client, method).side_effect = side_effect
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_boinc_client.close.assert_called_once()
