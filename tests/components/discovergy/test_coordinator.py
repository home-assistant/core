"""Tests for the Discovergy statistics import."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from itertools import pairwise
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pydiscovergy.const import Resolution
from pydiscovergy.error import DiscovergyClientError, HTTPError, InvalidLogin
from pydiscovergy.models import Reading
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.discovergy.const import DOMAIN
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import (
    get_metadata,
    statistics_during_period,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import GET_METERS

ELECTRICITY_METER_ID = "f8d610b7a8cc4e73939fa33b990ded54"
GAS_METER_ID = "d81a652fe0824f9a9d336016587d3b9d"
ENERGY = "discovergy:abc123_energy"
ENERGY_OUT = "discovergy:abc123_energy_out"
VOLUME = "discovergy:def456_volume"
STATISTIC_IDS = {ENERGY, ENERGY_OUT, VOLUME}
NOW = datetime(2026, 12, 3, 14, 45, tzinfo=dt_util.UTC)
COUNTER_START = datetime(2025, 1, 1, tzinfo=dt_util.UTC)
# Fetch start after setup: the 48 stored hours up to 13:00 are imported again
REIMPORT_START = datetime(2026, 12, 1, 15, tzinfo=dt_util.UTC)
# Raw counter increase per hour: 1 kWh, 0.5 kWh and 0.125 m³
HOURLY_INCREASE = {
    "energy": 10_000_000_000,
    "energyOut": 5_000_000_000,
    "volume": 125,
}


class FakeMeterApi:
    """Serve readings of meters whose counters increase at a constant rate."""

    def __init__(self) -> None:
        """Initialize the fake API."""
        self.keys = set(HOURLY_INCREASE)
        self.first_measurement = COUNTER_START
        self.missing_hours: set[datetime] = set()
        self.volume_reset: datetime | None = None
        self.delay = timedelta(0)
        self.max_concurrent_requests = 0
        self._requests = 0

    async def _request(self) -> None:
        """Count the requests in flight while yielding to other tasks."""
        self._requests += 1
        self.max_concurrent_requests = max(self.max_concurrent_requests, self._requests)
        await asyncio.sleep(0)
        self._requests -= 1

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
        await self._request()
        now = dt_util.utcnow()
        return Reading(time=now, values=self._values(meter_id, now, self.keys))

    async def readings(
        self,
        meter_id: str,
        start_time: datetime,
        end_time: datetime,
        resolution: Resolution,
        field_names: list[str],
    ) -> list[Reading]:
        """Return the hourly readings between start and end, both inclusive."""
        assert resolution is Resolution.ONE_HOUR
        await self._request()
        keys = self.keys & set(field_names)
        assert end_time - start_time <= timedelta(days=93)
        end_time = min(end_time, dt_util.utcnow() - self.delay)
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
                        values=self._values(meter_id, time, keys),
                    )
                )
            time += timedelta(hours=1)
        return result


@pytest.fixture(autouse=True)
def mock_recorder(recorder_mock: Recorder) -> None:
    """Set up the recorder the statistics are imported into."""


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
            | {"firstMeasurementTime": int(first_measurement.timestamp() * 1000)},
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
        VOLUME: (first_hour, 0.125, 51),
    }


@pytest.mark.usefixtures("fake_api")
async def test_hourly_import(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the statistics are imported with one request per meter every hour."""
    await _setup(hass, config_entry)
    discovergy.meter_readings.reset_mock()

    await _next_poll(hass, freezer, timedelta(minutes=30))
    assert discovergy.meter_readings.call_count == 0

    await _next_poll(hass, freezer, timedelta(minutes=30))
    assert _fetch_starts(discovergy) == [REIMPORT_START]
    assert discovergy.meter_readings.call_count == 2

    assert await _statistics(hass, NOW - timedelta(hours=2)) == snapshot


@pytest.mark.usefixtures("fake_api")
async def test_resume_after_restart(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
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

    assert _fetch_starts(discovergy) == [REIMPORT_START]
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
    discovergy.meter_last_reading.reset_mock()
    discovergy.meter_readings.reset_mock()

    await _next_poll(hass, freezer, timedelta(hours=1))

    assert _fetch_starts(discovergy) == [REIMPORT_START]
    assert discovergy.meter_last_reading.call_count == 0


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


async def test_late_readings(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test readings published after newer ones move the gap to their hours."""
    await _setup(hass, config_entry)
    fake_api.missing_hours = {
        datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC),
        datetime(2026, 12, 3, 16, tzinfo=dt_util.UTC),
    }
    await _next_poll(hass, freezer, timedelta(hours=3))

    fake_api.missing_hours = set()
    await _next_poll(hass, freezer, timedelta(hours=1))

    rows = (await _statistics(hass, datetime(2026, 12, 3, 13, tzinfo=dt_util.UTC)))[
        ENERGY
    ]
    assert [
        (dt_util.utc_from_timestamp(row["start"]).hour, row["sum"] - previous["sum"])
        for previous, row in pairwise(rows)
    ] == [(14, 1.0), (15, 1.0), (16, 1.0), (17, 1.0)]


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


async def test_counter_reported_later(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a counter without readings gets statistics once it is reported."""
    fake_api.keys = {"energy", "volume"}
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    discovergy.meter_readings.reset_mock()

    freezer.tick(timedelta(hours=1))
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await _wait_import(hass)

    # The counter does not restart the backfill after a restart
    assert _fetch_starts(discovergy) == [REIMPORT_START]
    stats = await _statistics(hass, NOW - timedelta(hours=2))
    assert set(stats) == {ENERGY, VOLUME}

    fake_api.keys = set(HOURLY_INCREASE)
    await _next_poll(hass, freezer, timedelta(hours=1))

    # The first reading of the re-imported hours is the baseline of the counter
    rows = (await _statistics(hass, NOW - timedelta(days=3)))[ENERGY_OUT]
    assert (rows[0]["start"], rows[-1]["start"], rows[-1]["sum"], len(rows)) == (
        datetime(2026, 12, 1, 16, tzinfo=dt_util.UTC).timestamp(),
        datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC).timestamp(),
        24.0,
        48,
    )


@pytest.mark.parametrize(
    ("first_measurement", "initial_keys", "expected_starts"),
    [
        pytest.param(
            datetime(2026, 12, 3, 14, 30, tzinfo=dt_util.UTC),
            set(HOURLY_INCREASE),
            [datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC)],
            id="new_meter",
        ),
        pytest.param(
            COUNTER_START,
            {"energy", "volume"},
            [
                datetime(2026, 12, 3, 13, tzinfo=dt_util.UTC),
                datetime(2026, 12, 3, 14, tzinfo=dt_util.UTC),
                datetime(2026, 12, 3, 15, tzinfo=dt_util.UTC),
            ],
            id="counter_reported_later",
        ),
    ],
)
async def test_delayed_readings(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
    first_measurement: datetime,
    initial_keys: set[str],
    expected_starts: list[datetime],
) -> None:
    """Test a counter without statistics gets them when readings are published late."""
    fake_api.delay = timedelta(minutes=50)
    fake_api.first_measurement = first_measurement
    fake_api.keys = initial_keys
    discovergy.meters.return_value = [
        replace(
            meter,
            additional=meter.additional
            | {"firstMeasurementTime": int(first_measurement.timestamp() * 1000)},
        )
        for meter in GET_METERS
    ]
    await _setup(hass, config_entry)
    fake_api.keys = set(HOURLY_INCREASE)

    for _ in range(3):
        await _next_poll(hass, freezer, timedelta(hours=1))

    stats = await _statistics(hass, NOW - timedelta(hours=2))
    assert [row["start"] for row in stats[ENERGY_OUT]] == [
        start.timestamp() for start in expected_starts
    ]


@pytest.mark.parametrize("error", [HTTPError, DiscovergyClientError])
async def test_fetch_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
) -> None:
    """Test a failing import keeps the sensors available and retries every hour."""
    discovergy.meter_readings.side_effect = error
    await _setup(hass, config_entry)
    await _next_poll(hass, freezer, timedelta(hours=1))

    assert await _statistics(hass, NOW - timedelta(days=400)) == {}
    state = hass.states.get("sensor.electricity_teststrasse_1_total_consumption")
    assert state is not None
    assert state.state == "16839.75"
    assert (
        caplog.text.count(
            f"Error fetching Discovergy statistics {ELECTRICITY_METER_ID} data"
        )
        == 1
    )

    discovergy.meter_readings.side_effect = fake_api.readings
    await _next_poll(hass, freezer, timedelta(hours=1))

    assert (
        caplog.text.count(
            f"Fetching Discovergy statistics {ELECTRICITY_METER_ID} data recovered"
        )
        == 1
    )
    stats = await _statistics(hass, NOW - timedelta(days=400))
    assert {
        statistic_id: len(rows) for statistic_id, rows in stats.items()
    } == dict.fromkeys(STATISTIC_IDS, 365 * 24)


async def test_one_request_at_a_time(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
    fake_api: FakeMeterApi,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the API is never called concurrently, as inexogy rejects that."""
    # Two accounts with one meter each share the client IP
    discovergy.meters.side_effect = [GET_METERS[:1], GET_METERS[1:]]
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="other@example.org",
        data={CONF_EMAIL: "other@example.org", CONF_PASSWORD: "password"},
    ).add_to_hass(hass)
    await _setup(hass, config_entry)
    await _next_poll(hass, freezer, timedelta(hours=1))

    assert fake_api.max_concurrent_requests == 1


async def test_fetch_auth_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
) -> None:
    """Test an authentication error of the import starts a reauth flow."""
    discovergy.meter_readings.side_effect = InvalidLogin
    await _setup(hass, config_entry)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_meter_without_statistics(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    discovergy: AsyncMock,
) -> None:
    """Test no hourly readings are fetched for meters without counters."""
    discovergy.meters.return_value = [
        replace(GET_METERS[0], measurement_type="WATER"),
        GET_METERS[1],
    ]
    await _setup(hass, config_entry)

    assert {
        call.kwargs["meter_id"] for call in discovergy.meter_readings.call_args_list
    } == {GAS_METER_ID}
