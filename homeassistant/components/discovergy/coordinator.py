"""DataUpdateCoordinator for the Discovergy integration."""

import asyncio
from datetime import datetime, timedelta
import logging
import random
from typing import override

from pydiscovergy import Discovergy
from pydiscovergy.const import Resolution
from pydiscovergy.error import DiscovergyClientError, HTTPError, InvalidLogin
from pydiscovergy.models import Meter, Reading

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    StatisticsRow,
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN, ELECTRICITY_ENERGY_SCALE, GAS_VOLUME_SCALE

_LOGGER = logging.getLogger(__name__)

type DiscovergyConfigEntry = ConfigEntry[list[DiscovergyUpdateCoordinator]]
type _StatisticSensor = tuple[str, str, int, str | None, str]
# (running sum, last-seen reading time, last-seen scaled value)
type _KeyState = tuple[float, datetime | None, float | None]

# (api_value_key, statistic_id_suffix, scale, unit_class, unit_of_measurement)
_ELECTRICITY_STATISTIC_SENSORS: list[_StatisticSensor] = [
    (
        "energy",
        "_energy",
        ELECTRICITY_ENERGY_SCALE,
        EnergyConverter.UNIT_CLASS,
        UnitOfEnergy.KILO_WATT_HOUR,
    ),
    (
        "energyOut",
        "_energy_out",
        ELECTRICITY_ENERGY_SCALE,
        EnergyConverter.UNIT_CLASS,
        UnitOfEnergy.KILO_WATT_HOUR,
    ),
]

_GAS_STATISTIC_SENSORS: list[_StatisticSensor] = [
    (
        "volume",
        "_volume",
        GAS_VOLUME_SCALE,
        None,
        UnitOfVolume.CUBIC_METERS,
    ),
]

# How far back to fetch on the very first backfill
_INITIAL_BACKFILL_DAYS = 365

# Large backfills (first-ever setup, or catching up after a long outage) are
# split into small windows and spaced out so a single query never asks the
# API for a huge amount of history at once.
_BACKFILL_BATCH_DAYS = 5
_BACKFILL_GAP_THRESHOLD = timedelta(days=_BACKFILL_BATCH_DAYS)
_BACKFILL_DELAY_MIN_SECONDS = 5
_BACKFILL_DELAY_MAX_SECONDS = 30
_BACKFILL_MAX_EMPTY_BATCHES = 3


def _get_last_statistics(
    hass: HomeAssistant, statistic_ids: list[str]
) -> dict[str, list[StatisticsRow]]:
    """Return the last statistic row of each statistic id."""
    last_stats: dict[str, list[StatisticsRow]] = {}
    for statistic_id in statistic_ids:
        last_stats |= get_last_statistics(hass, 1, statistic_id, True, {"sum"})
    return last_stats


class DiscovergyUpdateCoordinator(DataUpdateCoordinator[Reading]):
    """The Discovergy update coordinator."""

    config_entry: DiscovergyConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: DiscovergyConfigEntry,
        meter: Meter,
        discovergy_client: Discovergy,
    ) -> None:
        """Initialize the Discovergy coordinator."""
        self.meter = meter
        self.discovergy_client = discovergy_client
        self._backfill_task: asyncio.Task[None] | None = None

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"Discovergy meter {meter.meter_id}",
            update_interval=timedelta(seconds=30),
        )

    @override
    async def _async_update_data(self) -> Reading:
        """Get last reading for meter."""
        try:
            reading = await self.discovergy_client.meter_last_reading(
                meter_id=self.meter.meter_id
            )
        except InvalidLogin as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except (HTTPError, DiscovergyClientError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="reading_update_failed",
                translation_placeholders={"meter_id": self.meter.meter_id},
            ) from err

        # Only fetch historical statistics when the meter has a new data point.
        # self.data is None on the very first poll.
        if self.data is None or reading.time != self.data.time:
            await self._async_maybe_insert_statistics()

        return reading

    async def async_wait_backfill(self) -> None:
        """Wait for any in-progress statistics backfill to complete."""
        if self._backfill_task:
            await self._backfill_task

    def _backfill_done_callback(self, task: asyncio.Task[None]) -> None:
        """Log any exception from a completed backfill task."""
        if task.cancelled():
            return
        if exc := task.exception():
            _LOGGER.error(
                "Statistics backfill for %s failed", self.meter.meter_id, exc_info=exc
            )
            return
        _LOGGER.info(
            "Finished historical statistics backfill for meter %s", self.meter.meter_id
        )

    def _statistic_sensors(self) -> list[_StatisticSensor]:
        """Return the statistic sensor descriptors for this meter type."""
        if self.meter.measurement_type == "ELECTRICITY":
            return _ELECTRICITY_STATISTIC_SENSORS
        if self.meter.measurement_type == "GAS":
            return _GAS_STATISTIC_SENSORS
        return []

    def _make_statistic_id(self, suffix: str) -> str:
        """Return a valid external statistic_id for this meter."""
        serial = self.meter.full_serial_number.lower().replace("-", "_")
        return f"{DOMAIN}:{serial}{suffix}"

    def _reading_time_as_utc(self, reading_time: datetime) -> datetime:
        """Return reading time as UTC-aware datetime floored to the hour."""
        aware = (
            reading_time.replace(tzinfo=dt_util.UTC)
            if reading_time.tzinfo is None
            else dt_util.as_utc(reading_time)
        )
        return aware.replace(minute=0, second=0, microsecond=0)

    async def _async_last_stats(
        self, sensors: list[_StatisticSensor]
    ) -> tuple[dict[str, _KeyState], datetime]:
        """Return the last-recorded sum/timestamp per key and the time to resume from."""
        statistic_ids = [self._make_statistic_id(sensor[1]) for sensor in sensors]
        last_stats = await get_instance(self.hass).async_add_executor_job(
            _get_last_statistics, self.hass, statistic_ids
        )
        last_stats_per_key: dict[str, _KeyState] = {}
        earliest_from_time = dt_util.utcnow()

        for (api_key, *_), statistic_id in zip(sensors, statistic_ids, strict=True):
            if rows := last_stats.get(statistic_id):
                last_stat = rows[0]
                last_sum = last_stat["sum"] or 0.0
                last_stat_time = dt_util.utc_from_timestamp(last_stat["start"])
                last_stats_per_key[api_key] = (last_sum, last_stat_time, None)
                earliest_from_time = min(earliest_from_time, last_stat_time)
            else:
                last_stats_per_key[api_key] = (0.0, None, None)
                earliest_from_time = dt_util.utcnow() - timedelta(
                    days=_INITIAL_BACKFILL_DAYS
                )

        return last_stats_per_key, earliest_from_time

    async def _async_fetch_readings(
        self, start_time: datetime, end_time: datetime
    ) -> list[Reading] | None:
        """Fetch readings for a single window, or None if the request failed."""
        try:
            return await self.discovergy_client.meter_readings(
                meter_id=self.meter.meter_id,
                start_time=start_time,
                end_time=end_time,
                resolution=Resolution.ONE_HOUR,
            )
        except (HTTPError, DiscovergyClientError) as err:
            _LOGGER.debug(
                "Failed to fetch historical readings for %s: %s",
                self.meter.meter_id,
                err,
            )
            return None

    async def _async_maybe_insert_statistics(self) -> None:
        """Fetch statistics and inject them, deferring large gaps to a background task.

        A single meter_readings API call is made for a small/steady-state gap.
        A large gap (first-ever backfill, or catching up after a long outage)
        is instead handed off to a background task that walks it in small,
        spaced-out batches so the API never sees one huge query.
        """
        if self._backfill_task is not None and not self._backfill_task.done():
            return

        sensors = self._statistic_sensors()
        if not sensors:
            return

        last_stats_per_key, earliest_from_time = await self._async_last_stats(sensors)
        now = dt_util.utcnow()

        if now - earliest_from_time > _BACKFILL_GAP_THRESHOLD:
            _LOGGER.info(
                "Starting historical statistics backfill for %s meter %s back to %s;"
                " this runs in small batches in the background and can take a while",
                self.meter.measurement_type,
                self.meter.meter_id,
                earliest_from_time,
            )
            self._backfill_task = self.config_entry.async_create_background_task(
                self.hass,
                self._async_backfill(
                    sensors, last_stats_per_key, earliest_from_time, now
                ),
                f"discovergy_backfill_{self.meter.meter_id}",
            )
            self._backfill_task.add_done_callback(self._backfill_done_callback)
            return

        readings = await self._async_fetch_readings(earliest_from_time, now)
        if readings:
            self._store_statistics(sensors, readings, last_stats_per_key)

    async def _async_backfill(
        self,
        sensors: list[_StatisticSensor],
        key_state: dict[str, _KeyState],
        start_time: datetime,
        end_time: datetime,
    ) -> None:
        """Backfill a large gap in two phases.

        Phase 1 walks backwards from now without writing anything, to
        cheaply find where the meter's data actually starts (an early
        exit after a few empty batches, instead of always walking the
        full range). Phase 2 then walks forward from that point, storing
        each batch as soon as it's fetched.

        Storing incrementally (rather than only once the whole range has
        been processed) matters for two reasons: partial progress becomes
        visible quickly instead of only after the entire backfill
        finishes, and a restart resumes from the last stored batch
        instead of discarding all progress and starting over. Filling in
        oldest-to-newest is also required for the running sum to stay
        correct — it cannot be computed newest-to-oldest.

        key_state is carried across batches in memory rather than being
        re-read from the recorder each time: a batch can contain only a
        single new reading, which stores nothing (there is nothing yet to
        compute a delta from) but must still seed the baseline for the
        next batch, and the recorder has no record of that reading.
        """
        data_start = await self._async_probe_data_start(start_time, end_time)
        if data_start is None:
            _LOGGER.info(
                "No historical data found for meter %s between %s and %s",
                self.meter.meter_id,
                start_time,
                end_time,
            )
            return

        fetch_start = data_start
        while fetch_start < end_time:
            batch_end = min(
                fetch_start + timedelta(days=_BACKFILL_BATCH_DAYS), end_time
            )
            readings = await self._async_fetch_readings(fetch_start, batch_end)
            if readings is None:
                return
            if readings:
                key_state = self._store_statistics(sensors, readings, key_state)

            fetch_start = batch_end
            if fetch_start < end_time:
                await asyncio.sleep(
                    random.uniform(
                        _BACKFILL_DELAY_MIN_SECONDS, _BACKFILL_DELAY_MAX_SECONDS
                    )
                )

    async def _async_probe_data_start(
        self, start_time: datetime, end_time: datetime
    ) -> datetime | None:
        """Walk backwards from end_time, without writing, to find where data starts.

        Stops early after a run of empty batches so a meter with only
        recent history doesn't require walking (and waiting through) the
        entire backfill window before any data is found.
        """
        batch_end = end_time
        consecutive_empty = 0
        data_start: datetime | None = None

        while batch_end > start_time:
            batch_start = max(
                batch_end - timedelta(days=_BACKFILL_BATCH_DAYS), start_time
            )
            readings = await self._async_fetch_readings(batch_start, batch_end)
            if readings is None:
                return data_start

            if readings:
                data_start = batch_start
                consecutive_empty = 0
            else:
                consecutive_empty += 1
                if consecutive_empty >= _BACKFILL_MAX_EMPTY_BATCHES:
                    break

            batch_end = batch_start
            if batch_end > start_time:
                await asyncio.sleep(
                    random.uniform(
                        _BACKFILL_DELAY_MIN_SECONDS, _BACKFILL_DELAY_MAX_SECONDS
                    )
                )

        return data_start

    def _store_statistics(
        self,
        sensors: list[_StatisticSensor],
        readings: list[Reading],
        key_state: dict[str, _KeyState],
    ) -> dict[str, _KeyState]:
        """Compute per-key increments from readings and store as external statistics.

        Returns the updated per-key state (sum, last-seen reading time, and
        last-seen scaled value) so a caller processing multiple batches can
        carry it forward. The last-seen value must be tracked separately
        from what actually got stored: a batch containing only a single new
        reading stores nothing (there is nothing to compute a delta from),
        but that reading still has to serve as the baseline for the next
        batch, or the increment across the batch boundary would be lost.
        """
        updated_state: dict[str, _KeyState] = {}

        for api_key, suffix, scale, unit_class, unit in sensors:
            statistic_id = self._make_statistic_id(suffix)
            _sum, last_seen_time, prev_value = key_state[api_key]

            statistics: list[StatisticData] = []

            for reading in readings:
                raw = reading.values.get(api_key)
                if raw is None:
                    continue
                scaled = raw / scale
                start = self._reading_time_as_utc(reading.time)

                if last_seen_time is not None and start <= last_seen_time:
                    prev_value = scaled
                    continue

                if prev_value is None:
                    # First reading establishes the baseline; no increment to emit.
                    prev_value = scaled
                    last_seen_time = start
                    continue

                increment = scaled - prev_value
                if increment < 0:
                    # Meter correction or wrap; skip this interval.
                    prev_value = scaled
                    last_seen_time = start
                    continue

                _sum += increment
                prev_value = scaled
                last_seen_time = start
                statistics.append(StatisticData(start=start, state=increment, sum=_sum))

            updated_state[api_key] = (_sum, last_seen_time, prev_value)

            if not statistics:
                continue

            name_suffix = suffix.lstrip("_").replace("_", " ")
            metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{self.meter.measurement_type.lower()} {name_suffix}",
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=unit_class,
                unit_of_measurement=unit,
            )
            async_add_external_statistics(self.hass, metadata, statistics)

        return updated_state
