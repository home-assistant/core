"""Test the Emby integration setup."""

from unittest.mock import ANY, MagicMock

from pyemby import EmbyAuthError, EmbyConnectionError, EmbyError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server_class: MagicMock,
    mock_emby_server: MagicMock,
) -> None:
    """Test the connection starts on setup and stops on unload."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_emby_server_class.assert_called_once_with(
        "192.168.1.10",
        "test-api-key",
        8096,
        False,
        session=ANY,
        device_id=mock_config_entry.entry_id,
    )
    mock_emby_server.start.assert_called_once_with()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_emby_server.stop.assert_awaited_once_with()


async def test_stop_on_shutdown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test the connection stops when Home Assistant stops."""
    await setup_integration(hass, mock_config_entry)

    await hass.async_stop()

    mock_emby_server.stop.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("exception", "state"),
    [
        pytest.param(
            EmbyConnectionError("boom"),
            ConfigEntryState.SETUP_RETRY,
            id="cannot_connect",
        ),
        pytest.param(
            EmbyAuthError("rejected"), ConfigEntryState.SETUP_ERROR, id="invalid_auth"
        ),
        pytest.param(
            EmbyError("error"), ConfigEntryState.SETUP_RETRY, id="server_error"
        ),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
    exception: Exception,
    state: ConfigEntryState,
) -> None:
    """Test setup fails when the server info can't be fetched."""
    mock_emby_server.get_server_info.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is state
    mock_emby_server.start.assert_not_called()


async def test_setup_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test a rejected API key starts a reauthentication flow."""
    mock_emby_server.get_server_info.side_effect = EmbyAuthError("rejected")

    await setup_integration(hass, mock_config_entry)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
