"""Tests for the Kostal Plenticore integration setup."""

from unittest.mock import MagicMock

from pykoplenti import AuthenticationException
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant


async def test_setup_authentication_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_plenticore_client: MagicMock,
) -> None:
    """Test setup fails when logging in to the inverter fails."""
    mock_plenticore_client.login.side_effect = AuthenticationException(
        404, "invalid user"
    )
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "Authentication failed connecting to 192.168.1.2"

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_settings_fetched_once_for_all_platforms(
    hass: HomeAssistant,
    mock_plenticore_client: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the available settings are fetched once for all platforms.

    The number, select and switch platforms each need the available
    settings at setup, but the inverter serves requests sequentially:
    fetching them per platform delays startup by several seconds each.
    """
    assert init_integration.state is ConfigEntryState.LOADED
    assert mock_plenticore_client.get_settings.await_count == 1
    assert hass.states.get("number.scb_battery_min_soc") is not None
