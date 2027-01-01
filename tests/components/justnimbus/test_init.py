"""Tests for JustNimbus initialization."""

from unittest.mock import patch

from justnimbus.exceptions import JustNimbusConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.justnimbus.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import FIXTURE_OLD_USER_INPUT, FIXTURE_UNIQUE_ID, FIXTURE_USER_INPUT


async def test_config_entry_reauth_at_setup(hass: HomeAssistant) -> None:
    """Test that setting up with old config results in reauth."""
    mock_config = MockConfigEntry(
        domain=DOMAIN, unique_id=FIXTURE_UNIQUE_ID, data=FIXTURE_OLD_USER_INPUT
    )
    mock_config.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config.entry_id)
    await hass.async_block_till_done()

    assert mock_config.state is ConfigEntryState.SETUP_ERROR
    assert any(mock_config.async_get_active_flows(hass, {"reauth"}))


async def test_config_entry_connection_error_at_setup(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a connection error during setup results in retry."""
    mock_config = MockConfigEntry(
        domain=DOMAIN, unique_id=FIXTURE_UNIQUE_ID, data=FIXTURE_USER_INPUT
    )
    mock_config.add_to_hass(hass)
    with patch(
        "homeassistant.components.justnimbus.coordinator.justnimbus.JustNimbusClient.get_data",
        side_effect=JustNimbusConnectionError("connection failed"),
    ):
        await hass.config_entries.async_setup(mock_config.entry_id)
        await hass.async_block_till_done()

    assert mock_config.state is ConfigEntryState.SETUP_RETRY
    assert "Unexpected error fetching justnimbus data" not in caplog.text
