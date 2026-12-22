"""Tests for the ZAMG diagnostics."""

from datetime import datetime
from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import TEST_STATION_ID


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics of a loaded entry."""
    mock_zamg_coordinator.update.return_value = {
        TEST_STATION_ID: {
            "TL": {"name": "Lufttemperatur", "unit": "°C", "data": 4.2},
            "P": {"name": "Luftdruck", "unit": "hPa", "data": 980.1},
            "RF": {"name": "Relative Feuchte", "unit": "%", "data": 81.0},
        }
    }
    mock_zamg_coordinator.last_update = datetime(
        2026, 12, 16, 10, 0, tzinfo=dt_util.UTC
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)
        == snapshot
    )
