"""Tests for the eGauge energy statistics."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
    get_start_time,
    statistics_during_period,
)

from homeassistant.components.egauge.const import CONF_INVERT_REGISTERS
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

ENTITY_ID = "sensor.egauge_home_grid_energy"
WS_PER_KWH = 3600000.0


async def test_inverted_energy_compiles_an_increasing_sum(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_egauge_client: MagicMock,
) -> None:
    """Test an inverted register whose counter runs negative sums its energy.

    The counter falls from -125 to -126 kWh while the register consumes, so
    the inverted sensor rises from 125 to 126 kWh and the recorder adds 1 kWh.
    """
    period = get_start_time(dt_util.utcnow()) + timedelta(minutes=5)
    freezer.move_to(period + timedelta(seconds=1))
    mock_egauge_client.get_current_measurements.return_value = {"Grid": -1500.0}
    mock_egauge_client.get_current_counters.return_value = {"Grid": -125.0 * WS_PER_KWH}
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_INVERT_REGISTERS: ["Grid"]}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for kwh in (-125.5, -126.0):
        mock_egauge_client.get_current_counters.return_value = {
            "Grid": kwh * WS_PER_KWH
        }
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)

    do_adhoc_statistics(hass, start=period)
    await async_wait_recording_done(hass)

    stats = statistics_during_period(hass, period, period="5minute")[ENTITY_ID]
    assert [(stat["state"], stat["sum"]) for stat in stats] == [(126.0, 1.0)]
