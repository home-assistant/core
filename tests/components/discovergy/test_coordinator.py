"""Tests for the Discovergy statistics import."""

from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pydiscovergy.const import Resolution
from pydiscovergy.error import HTTPError
from pydiscovergy.models import Reading
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.discovergy.const import DOMAIN
from homeassistant.components.recorder.statistics import (
    get_metadata,
    statistics_during_period,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import GET_METERS

ELECTRICITY_METER_ID = "f8d610b7a8cc4e73939fa33b990ded54"
ENERGY = "discovergy:abc123_energy"
ENERGY_OUT = "discovergy:abc123_energy_out"
VOLUME = "discovergy:def456_volume"
STATISTIC_IDS = {ENERGY, ENERGY_OUT, VOLUME}
NOW = datetime(2026, 12, 3, 14, 45, tzinfo=dt_util.UTC)
COUNTER_START = datetime(2025, 1, 1, tzinfo=dt_util.UTC)
# Raw counter increase per hour: 1 kWh, 0.5 kWh and 0.1 m³
HOURLY_INCREASE = {
    "energy": 10_000_000_000,
    "energyOut": 5_000_000_000,
    "volume": 100,
}


class FakeMeterApi:
    """Serve readings of meters whose counters increase at a constant rate."""

    def __init__(self) -> None:
        """Initialize the fake API."""
        self.keys = set(HOURLY_INCREASE)
        self.hourly_keys = set(HOURLY_INCREASE)
        self.first_measurement = COUNTER_START
        self.missing_hours: set[datetime] = set()
        self.volume_reset: datetime | None = None

    def _values(
        self, meter_id: str, time: datetime, keys: set[str]
    ) -> dict[str, float]:
        keys = keys & (
            {"energy", "energyOut"} if meter_id == ELECTRICITY_METER_ID else {"volume"}
        )
        hours = (time - COUNTER_START) / timedelta(hours=1)
        values = {key: HOURLY_INCREASE[key] * hours for key in keys}
        if (
            "volume" in values
            and self.volume_reset is not None
            and time >= self.volume_reset
        ):
            values["volume"] -= 50 * HOURLY_INCREASE["volume"]
        return values

    async def last_reading(self, meter_id: str) -> Reading:
        """Return the current counter values."""
        now = dt_util.utcnow()
        return Reading(time=now, values=self._values(meter_id, now, self.keys))

    async def readings(
        self,
        meter_id: str,
        start_time: datetime,
        end_time: datetime,
        resolution: Resolution,
    ) -> list[Reading]:
        """Return the hourly readings between start and end, both inclusive."""
        assert resolution is Resolution.ONE_HOUR
        assert end_time - start_time <= timedelta(days=93)
        start_time = max(start_time, self.first_measurement)
        time = start_time.replace(minute=0, second=0, microsecond=0)
        if time < start_time:
            time += timedelta(hours=1)
        result = []
        while time <= end_time:
            if time not in self.missing_hours:
                result.append(
                    Reading(
                        time=time,
                        values=self._values(meter_id, time, self.hourly_keys),
                    )
                )
            time += timedelta(hours=1)
        return result


@pytest.fixture
def fake_api(discovergy: AsyncMock, freezer: FrozenDateTimeFactory) -> FakeMeterApi:
    """Serve readings of the fake meters through the mocked client."""
    freezer.move_to(NOW)
    api = FakeMeterApi()
    discovergy.meter_last_reading.side_effect = api.last_reading
    discovergy.meter_readings.side_effect = api.readings
    return api


async def _setup(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await _wait_import(hass)


async def _wait_import(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


async def _next_poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await _wait_import(hass)


async def _statistics(
    hass: HomeAssistant, start: datetime
) -> dict[str, list[dict[str, float]]]:
    return await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        None,
        STATISTIC_IDS,
        "hour",
        None,
        {"state", "sum"},
    )


def _fetch_starts(discovergy: AsyncMock) -> list[datetime]:
    return [
        call.kwargs["start_time"]
        for call in discovergy.meter_readings.call_args_list
        if call.kwargs["meter_id"] == ELECTRICITY_METER_ID
    ]


@pytest.mark.usefixtures("fake_api")
async def test_initial_backfill(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the first import backfills a year in windows the API accepts."""
    await _setup(hass, config_entry)

    first_hour = datetime(2025, 12, 3, 14, tzinfo=dt_util.UTC)
    assert _fetch_starts(discovergy) == [
        first_hour + timedelta(days=93) * window for window in range(4)
    ]

    stats = await _statistics(hass, first_hour - timedelta(days=1))
    assert {
        statistic_id: len(rows) for statistic_id, rows in stats.items()
    } == dict.fromkeys(STATISTIC_IDS, 365 * 24)
    # The reading at 14:00 closes the hour starting at 13:00
    assert {
        statistic_id: (rows[0]["start"], rows[-1]["start"])
        for statistic_id, rows in stats.items()
    } == {
        statistic_id: (
            first_hour.timestamp(),
            datetime(2026, 12, 3, 13, tzinfo=dt_util.UTC).timestamp(),
        )
        for statistic_id in STATISTIC_IDS
    }
    assert await _statistics(hass, NOW - timedelta(hours=3)) == snapshot(
        name="statistics"
    )
    metadata = await hass.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids=STATISTIC_IDS)
    )
    assert {
        statistic_id: meta for statistic_id, (_, meta) in metadata.items()
    } == snapshot(name="metadata")


async def test_backfill_recent_meter(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
) -> None:
    """Test the backfill of a meter measuring for less than a year."""
    first_measurement = datetime(2026, 12, 1, 10, 30, tzinfo=dt_util.UTC)
    fake_api.first_measurement = first_measurement
    discovergy.meters.return_value = [
        replace(
            meter,
            additional=meter.additional
            | {"first_measurement_time": int(first_measurement.timestamp() * 1000)},
        )
        for meter in GET_METERS
    ]
    await _setup(hass, config_entry)

    assert _fetch_starts(discovergy) == [datetime(2026, 12, 1, 10, tzinfo=dt_util.UTC)]
    stats = await _statistics(hass, first_measurement - timedelta(days=1))
    # The first hourly reading at 11:00 is the baseline of the following hours
    first_hour = datetime(2026, 12, 1, 11, tzinfo=dt_util.UTC).timestamp()
    assert {
        statistic_id: (rows[0]["start"], rows[0]["sum"], len(rows))
        for statistic_id, rows in stats.items()
    } == {
        ENERGY: (first_hour, 1.0, 51),
        ENERGY_OUT: (first_hour, 0.5, 51),
        VOLUME: (first_hour, pytest.approx(0.1), 51),
    }


@pytest.mark.usefixtures("fake_api")
async def test_hourly_import(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test only one request per meter and new hour is made."""
    await _setup(hass, config_entry)
    discovergy.meter_readings.reset_mock()

    await _next_poll(hass, freezer, timedelta(minutes=10))
    assert discovergy.meter_readings.call_count == 0

    await _next_poll(hass, freezer, timedelta(minutes=10))
    assert _fetch_starts(discovergy) == [datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC)]
    assert discovergy.meter_readings.call_count == 2

    assert await _statistics(hass, NOW - timedelta(hours=2)) == snapshot


async def test_resume_after_restart(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the import continues after the last statistic after a restart."""
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    discovergy.meter_readings.reset_mock()

    freezer.tick(timedelta(hours=5))
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await _wait_import(hass)

    assert _fetch_starts(discovergy) == [datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC)]
    assert await _statistics(hass, NOW - timedelta(hours=2)) == snapshot


@pytest.mark.usefixtures("fake_api")
async def test_import_with_disabled_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test statistics keep updating when all sensors are disabled."""
    config_entry.add_to_hass(hass)
    for unique_id in ("abc123-energy", "abc123-energyOut", "def456-volume"):
        entity_registry.async_get_or_create(
            SENSOR_DOMAIN,
            DOMAIN,
            unique_id,
            config_entry=config_entry,
            disabled_by=er.RegistryEntryDisabler.USER,
        )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await _wait_import(hass)
    # No sensor entity is added that could keep the coordinators polling
    assert hass.states.async_all() == []
    discovergy.meter_readings.reset_mock()

    await _next_poll(hass, freezer, timedelta(hours=1))

    assert _fetch_starts(discovergy) == [datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC)]


async def test_missing_hours(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a gap in the hourly readings is added to the hour after the gap."""
    await _setup(hass, config_entry)
    fake_api.missing_hours = {
        datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC),
        datetime(2026, 12, 3, 16, tzinfo=dt_util.UTC),
    }

    await _next_poll(hass, freezer, timedelta(hours=3))

    assert await _statistics(hass, NOW - timedelta(hours=2)) == snapshot


async def test_counter_correction(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a decreasing counter does not decrease the sum."""
    await _setup(hass, config_entry)
    fake_api.volume_reset = datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC)

    await _next_poll(hass, freezer, timedelta(hours=2))

    assert await _statistics(hass, NOW - timedelta(hours=2)) == snapshot


@pytest.mark.parametrize(
    ("keys", "hourly_keys"),
    [
        pytest.param({"energy", "volume"}, {"energy", "volume"}, id="not_reported"),
        pytest.param(
            {"energy", "energyOut", "volume"},
            {"energy", "volume"},
            id="no_hourly_readings",
        ),
    ],
)
async def test_missing_counter(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
    keys: set[str],
    hourly_keys: set[str],
) -> None:
    """Test a counter without hourly readings does not restart the backfill."""
    fake_api.keys = keys
    fake_api.hourly_keys = hourly_keys
    await _setup(hass, config_entry)
    discovergy.meter_readings.reset_mock()

    await _next_poll(hass, freezer, timedelta(hours=1))

    assert _fetch_starts(discovergy) == [datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC)]
    stats = await _statistics(hass, NOW - timedelta(hours=2))
    assert set(stats) == {ENERGY, VOLUME}


async def test_fetch_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing import keeps the sensors available and retries next hour."""
    discovergy.meter_readings.side_effect = HTTPError
    await _setup(hass, config_entry)

    assert await _statistics(hass, NOW - timedelta(days=400)) == {}
    state = hass.states.get("sensor.electricity_teststrasse_1_total_consumption")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    discovergy.meter_readings.side_effect = fake_api.readings
    await _next_poll(hass, freezer, timedelta(hours=1))

    stats = await _statistics(hass, NOW - timedelta(days=400))
    assert {
        statistic_id: len(rows) for statistic_id, rows in stats.items()
    } == dict.fromkeys(STATISTIC_IDS, 365 * 24)
