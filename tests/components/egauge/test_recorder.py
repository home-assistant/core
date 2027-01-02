"""Tests for the eGauge energy statistics."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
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

ORIGINAL = "sensor.egauge_home_grid_energy"
INVERTED = "sensor.egauge_home_grid_inverted_energy"
WS_PER_KWH = 3600000.0


class _Meter:
    """Drive the Grid register of a set-up eGauge entry through time."""

    def __init__(
        self,
        hass: HomeAssistant,
        freezer: FrozenDateTimeFactory,
        entry: MockConfigEntry,
        client: MagicMock,
    ) -> None:
        self.hass = hass
        self.freezer = freezer
        self.entry = entry
        self.client = client
        self.periods: list[datetime] = []

    def set_counter(self, kwh: float) -> None:
        self.client.get_current_counters.return_value = {"Grid": kwh * WS_PER_KWH}

    async def setup(self, kwh: float) -> None:
        self.client.get_current_measurements.return_value = {"Grid": -1500.0}
        self.set_counter(kwh)
        self.entry.add_to_hass(self.hass)
        await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()

    async def poll(self, kwh: float) -> None:
        self.set_counter(kwh)
        self.freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(self.hass)
        await self.hass.async_block_till_done(wait_background_tasks=True)

    async def invert(self, registers: list[str]) -> None:
        result = await self.hass.config_entries.options.async_init(self.entry.entry_id)
        await self.hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_INVERT_REGISTERS: registers}
        )
        await self.hass.async_block_till_done()

    async def end_period(self) -> None:
        """Move into the next period and compile the one that ended.

        The recorder compiles each period just after it ends, with the state
        class the sensor has at that moment.
        """
        await async_wait_recording_done(self.hass)
        ended = get_start_time(dt_util.utcnow())
        self.freezer.move_to(ended + timedelta(minutes=5, seconds=1))
        do_adhoc_statistics(self.hass, start=ended)
        await async_wait_recording_done(self.hass)
        self.periods.append(ended)

    def statistics(self, entity_id: str) -> list[tuple[float, float]]:
        """Return the state and sum of each period compiled for an entity."""
        stats = statistics_during_period(self.hass, self.periods[0], period="5minute")
        return [
            (round(stat["state"], 3), round(stat["sum"], 3))
            for stat in stats.get(entity_id, [])
        ]


@pytest.fixture
def meter(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_egauge_client: MagicMock,
) -> _Meter:
    """Return a driver for the Grid register, at the start of a period."""
    freezer.move_to(get_start_time(dt_util.utcnow()) + timedelta(minutes=5, seconds=1))
    return _Meter(hass, freezer, mock_config_entry, mock_egauge_client)


async def test_inverting_after_negative_history(meter: _Meter) -> None:
    """Test inverting a register that was recorded while it read backwards.

    The inverted energy is a separate statistic, so it counts exactly the
    energy used after inversion. The original statistic skipped the negative
    samples before inversion, as it always has, and gains nothing after it.
    """
    await meter.setup(-125.0)
    await meter.poll(-125.5)
    await meter.poll(-126.0)
    await meter.end_period()

    await meter.poll(-126.5)
    await meter.invert(["Grid"])
    await meter.poll(-127.0)
    await meter.poll(-127.5)
    await meter.end_period()

    await meter.poll(-128.0)
    await meter.poll(-128.5)
    await meter.end_period()

    assert meter.statistics(INVERTED) == [(1.0, 1.0), (2.0, 2.0)]
    assert meter.statistics(ORIGINAL) == [(-125.0, 0.0)] * 3


async def test_inverting_a_positive_counter_counts_usage(meter: _Meter) -> None:
    """Test a register reading negative power over a positive counter.

    Negating its counter would give a negative total; counting from the
    baseline rises by what the register uses.
    """
    await meter.setup(500.0)
    await meter.poll(499.5)
    await meter.end_period()

    await meter.invert(["Grid"])
    await meter.poll(499.0)
    await meter.poll(498.5)
    await meter.end_period()

    await meter.poll(498.0)
    await meter.end_period()

    assert meter.statistics(INVERTED) == [(1.0, 1.0), (1.5, 1.5)]


async def test_inverting_again_starts_a_new_cycle(meter: _Meter) -> None:
    """Test inverting a register again counts on from the earlier sum.

    Inverting again stores a new baseline, so the reading starts at 0 in a
    new cycle and the sum continues without a step.
    """
    await meter.setup(-125.0)
    await meter.invert(["Grid"])
    await meter.poll(-126.0)
    await meter.end_period()

    await meter.invert([])
    await meter.poll(-127.0)
    await meter.end_period()

    await meter.invert(["Grid"])
    await meter.poll(-128.0)
    await meter.end_period()

    await meter.poll(-129.0)
    await meter.end_period()

    # Nothing is added while the register is not inverted.
    assert meter.statistics(INVERTED) == [
        (1.0, 1.0),
        (1.0, 1.0),
        (1.0, 2.0),
        (2.0, 3.0),
    ]


async def test_a_net_register_counts_export_against_import(meter: _Meter) -> None:
    """Test an inverted total that falls while the register exports.

    A net register's counter can run either way. The inverted energy is a
    signed total, so a fall subtracts what was exported rather than being
    read as a meter reset that adds the whole reading again.
    """
    await meter.setup(-100.0)
    await meter.invert(["Grid"])
    await meter.poll(-101.0)
    await meter.poll(-100.8)
    await meter.end_period()

    await meter.poll(-101.8)
    await meter.end_period()

    assert meter.statistics(INVERTED) == [(0.8, 0.8), (1.8, 1.8)]


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        pytest.param(
            480.0,
            [(500.0, 0.0), (500.0, 0.0), (479.0, -21.0)],
            id="fall_under_10_percent",
        ),
        pytest.param(
            400.0,
            [(500.0, 0.0), (500.0, 0.0), (399.0, 399.0)],
            id="fall_over_10_percent",
        ),
    ],
)
async def test_uninverting_a_positive_counter_that_fell(
    meter: _Meter, after: float, expected: list[tuple[float, float]]
) -> None:
    """Test the original statistic when a positive counter returns lower.

    The original sensor returns with the raw counter, compared with the last
    reading it recorded. A fall of under 10 % is a dip and subtracts the
    fall; a larger fall is read as a meter reset and adds the whole counter.
    """
    await meter.setup(500.0)
    await meter.end_period()

    await meter.invert(["Grid"])
    await meter.poll(after + 1.0)
    await meter.end_period()

    await meter.invert([])
    await meter.poll(after - 1.0)
    await meter.end_period()

    assert meter.statistics(ORIGINAL) == expected
