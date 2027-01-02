"""Test the lg_soundbar integration setup."""

from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration


async def test_setup_retries_when_the_connection_fails(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a connection failure moves the entry to setup retry."""
    mock_temescal.side_effect = OSError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.async_entity_ids() == []
