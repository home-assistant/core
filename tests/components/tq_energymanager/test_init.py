"""Test the tq_energymanager integration setup."""

import logging
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from tqenergymanager300 import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerConnectionError,
    TqEnergyManagerResponseError,
)

from homeassistant.components.tq_energymanager.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from .conftest import MOCK_MEASUREMENTS

POWER_ENTITY = "sensor.energy_manager_300_purchase_active_power"


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting up and unloading the config entry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # Logging in is left to the library.
    mock_client.login.assert_not_called()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("side_effect", "state"),
    [
        (TqEnergyManagerConnectionError, ConfigEntryState.SETUP_RETRY),
        (TqEnergyManagerResponseError, ConfigEntryState.SETUP_RETRY),
        (TqEnergyManagerAuthenticationError, ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    state: ConfigEntryState,
) -> None:
    """Test library errors during setup are translated."""
    mock_client.fetch_data.side_effect = side_effect
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state


async def test_setup_auth_failed(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test rejected credentials are reported as an authentication failure."""
    mock_client.fetch_data.side_effect = TqEnergyManagerAuthenticationError
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "Invalid credentials"
    # No reauthentication flow is implemented yet, so none is started.
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize(
    ("side_effect", "log_level", "log_message"),
    [
        (TqEnergyManagerConnectionError, logging.INFO, "is unavailable"),
        (TqEnergyManagerResponseError, logging.ERROR, "Error fetching"),
    ],
)
async def test_unavailable_on_update_error_and_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    log_level: int,
    log_message: str,
) -> None:
    """Test entities become unavailable on errors and recover afterwards."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    caplog.clear()
    mock_client.fetch_data.side_effect = side_effect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(POWER_ENTITY).state == STATE_UNAVAILABLE
    records = [r for r in caplog.records if log_message in r.getMessage()]
    assert [r.levelno for r in records] == [log_level]

    mock_client.fetch_data.side_effect = None
    mock_client.fetch_data.return_value = dict(
        MOCK_MEASUREMENTS, active_power_purchase=999.0
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(POWER_ENTITY).state == "999.0"
    mock_client.login.assert_not_called()


async def test_auth_failed_during_update_stops_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test rejected credentials make entities unavailable and stop polling."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.fetch_data.side_effect = TqEnergyManagerAuthenticationError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(POWER_ENTITY).state == STATE_UNAVAILABLE
    calls = mock_client.fetch_data.call_count

    # The device is not polled again with credentials it rejected.
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_data.call_count == calls
    assert not hass.config_entries.flow.async_progress()
