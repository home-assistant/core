"""Test Discovergy component setup."""

from unittest.mock import AsyncMock

from pydiscovergy.error import DiscovergyClientError, HTTPError, InvalidLogin
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


@pytest.mark.usefixtures("discovergy")
async def test_config_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test for setup success."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("error", "expected_state"),
    [
        (InvalidLogin, ConfigEntryState.SETUP_ERROR),
        (HTTPError, ConfigEntryState.SETUP_RETRY),
        (DiscovergyClientError, ConfigEntryState.SETUP_RETRY),
        (Exception, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_config_not_ready(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    error: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test for setup failure."""
    config_entry.add_to_hass(hass)

    discovergy.meters.side_effect = error

    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is expected_state


@pytest.mark.usefixtures("setup_integration")
async def test_reload_config_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test config entry reload."""
    new_data = {"email": "abc@example.com", "password": "password"}

    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.config_entries.async_update_entry(config_entry, data=new_data)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.data == new_data


async def test_setup_without_recorder(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
) -> None:
    """Test the sensors load without the recorder and no statistics are imported."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.electricity_teststrasse_1_total_consumption")
    discovergy.meter_readings.assert_not_called()
