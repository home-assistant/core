"""Import correctly timestamped hourly statistics for the Sense trend sensors."""

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
import logging
from typing import Any

from sense_energy import ASyncSenseable, Scale

from homeassistant.components.recorder import (
    DOMAIN as RECORDER_DOMAIN,
    get_instance,
    is_entity_recorded,
)
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    StatisticsRow,
    async_import_statistics,
    get_last_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    CONSUMPTION_ID,
    DOMAIN,
    FROM_GRID_ID,
    NET_PRODUCTION_ID,
    PRODUCTION_ID,
    TO_GRID_ID,
    TREND_UPDATE_MINUTES,
    TRENDS_SENSOR_TYPES,
)

_LOGGER = logging.getLogger(__name__)
WINDOW_HOURS = 6
MAX_CACHED_HOURS = 24
MAX_BACKFILL_HOURS = 24
STORAGE_VERSION = 1

STATISTIC_VARIANTS = (CONSUMPTION_ID, PRODUCTION_ID, FROM_GRID_ID, TO_GRID_ID)
NETTED_VARIANTS = ("netted_to_grid", "netted_from_grid")
NETTED_RETENTION = timedelta(days=2)


def _as_utc_hour(value: datetime) -> datetime:
    """Return the start of the UTC hour containing value."""
    return dt_util.as_utc(value).replace(minute=0, second=0, microsecond=0)


def statistics_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the store remembering the import progress of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.statistics")


def _hours_between(first: datetime, end: datetime) -> list[datetime]:
    """Return every hour from first up to, but not including, end."""
    return [
        first + timedelta(hours=offset)
        for offset in range(round((end - first) / timedelta(hours=1)))
    ]


def _hours_since(day_start: datetime, hour: datetime) -> int:
    """Return how many hours of the day there are up to and including hour."""
    return round((hour - day_start) / timedelta(hours=1)) + 1


def _metadata(entity_id: str, unit: str) -> StatisticMetaData:
    """Return the statistics metadata for one taken-over entity."""
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=None,
        source=RECORDER_DOMAIN,
        statistic_id=entity_id,
        unit_class=EnergyConverter.UNIT_CLASS,
        unit_of_measurement=unit,
    )


class SenseStatistics:
    """Rewrite the recent hourly statistics of the Sense trend sensors.

    Sense only finalizes a clock hour once it has ended, so the trend sensors' live
    state always lags an hour and the recorder books it into the wrong bucket. This
    fetches each completed hour explicitly and imports it against the entities' own
    statistic IDs, which preserves their history and any Energy dashboard setup.

    Sense has no hourly grid import or export, only the hourly net. Its day-to-date
    totals do include grid energy that flowed both ways within an hour, which the net
    cancels out. Each hour's grid values are its net plus the growth of that netted
    energy since the previous hour was fetched, so every hour balances against its net
    and the day adds up to Sense's own totals. They are worked out at import time, so
    an hour filled in late takes its share from the hour after it.
    """

    def __init__(
        self, hass: HomeAssistant, gateway: ASyncSenseable, entry_id: str
    ) -> None:
        """Initialize."""
        self._hass = hass
        self._gateway = gateway
        self._store = statistics_store(hass, entry_id)
        self._hourly: dict[datetime, dict[str, float]] = {}
        # The day's netted grid energy as read when each hour was fetched.
        self._netted: dict[datetime, float] = {}
        self._provisional: tuple[datetime, dict[str, float]] | None = None
        self._loaded = False
        self._resume: datetime | None = None
        self._not_before: datetime | None = None
        self._lock = asyncio.Lock()

    async def _async_load(self, window_end: datetime) -> None:
        """Find where the imports before the last restart stopped.

        The recorder books an outage's energy into the hour it came back in, so the
        hours since the last import are rewritten together. An outage too long for
        that is left as the recorder wrote it.
        """
        self._loaded = True
        if (data := await self._store.async_load()) is None:
            return
        self._netted = {
            hour: value
            for key, value in data.get("netted", {}).items()
            if (hour := dt_util.parse_datetime(key)) is not None
        }
        if (last_imported := dt_util.parse_datetime(data["last_imported"])) is None:
            return
        resume = last_imported + timedelta(hours=1)
        if window_end - resume > timedelta(hours=WINDOW_HOURS + MAX_BACKFILL_HOURS):
            self._not_before = window_end + timedelta(hours=1)
        else:
            self._resume = resume

    async def async_import(self) -> None:
        """Fetch any hours still missing from the window and rewrite it."""
        async with self._lock:
            await self._async_import()

    async def _async_import(self) -> None:
        """Fetch any hours still missing from the window and rewrite it."""
        now = dt_util.utcnow()
        window_end = _as_utc_hour(now)
        window = _hours_between(window_end - timedelta(hours=WINDOW_HOURS), window_end)
        if not self._loaded:
            await self._async_load(window_end)

        first = window[0]
        if self._resume is not None:
            first = max(
                min(first, self._resume),
                window[0] - timedelta(hours=MAX_BACKFILL_HOURS),
            )
        previous_hourly = self._hourly.copy()
        previous_netted = self._netted.copy()
        read: list[datetime] = []
        try:
            for hour in _hours_between(first, window_end):
                if hour in self._hourly:
                    continue
                known = hour in self._netted
                if values := await self._async_fetch(hour):
                    self._hourly[hour] = values
                    if not known:
                        read.append(hour)
            self._spread_day_snapshot(read)
        except BaseException:
            self._hourly = previous_hourly
            self._netted = previous_netted
            raise

        if self._not_before is not None:
            first = max(first, self._not_before)
        hours = _hours_between(first, window_end)
        hourly = {
            hour: self._with_grid(hour, values, self._netted)
            for hour, values in self._hourly.items()
        }
        written_until = await self._async_import_hours(hours, hourly) if hours else None
        if now.minute < TREND_UPDATE_MINUTES[0]:
            self._hourly.pop(window[-1], None)
            self._netted.pop(window[-1], None)
        if written_until is not None:
            self._resume = (
                None
                if written_until >= hours[-1]
                else written_until + timedelta(hours=1)
            )
            # An evicted hour is still unsettled, so it is not counted as imported.
            if settled_hours := [
                hour for hour in hours if hour <= written_until and hour in self._hourly
            ]:
                await self._store.async_save(
                    {
                        "last_imported": settled_hours[-1].isoformat(),
                        "netted": {
                            hour.isoformat(): value
                            for hour, value in self._netted.items()
                        },
                    }
                )

        cutoff = window[-1] - timedelta(hours=MAX_CACHED_HOURS)
        for hour in [hour for hour in self._hourly if hour < cutoff]:
            del self._hourly[hour]
        for hour in [hour for hour in self._netted if hour < now - NETTED_RETENTION]:
            del self._netted[hour]
        if now.minute >= TREND_UPDATE_MINUTES[-1] and (
            values := await self._async_fetch(window_end, settled=False)
        ):
            self._provisional = (window_end, values)

    async def async_import_provisional(self) -> None:
        """Import the newest completed hour from its last in-progress reading.

        The recorder compiles that hour from its own running sum, which does not
        follow ours, so until the first refresh of the hour imports the final value
        the Energy dashboard shows a wrong bar for it. This makes no API calls.
        """
        async with self._lock:
            if self._provisional is None:
                return
            hour, values = self._provisional
            if hour != _as_utc_hour(dt_util.utcnow()) - timedelta(hours=1):
                return
            if self._not_before is not None and hour < self._not_before:
                return
            await self._async_import_hours([hour], {hour: values})

    async def _async_fetch(
        self, hour: datetime, settled: bool = True
    ) -> dict[str, float] | None:
        """Fetch the energy of one hour, or None if Sense answered for another.

        A settled hour's values hold its net, as its grid values depend on the
        netted readings around it. An unsettled hour's netted reading is not kept, so
        the next hour does not build on it, and its grid values are worked out now.
        """
        await self._gateway.get_trend_data(Scale.HOUR, hour)
        start = self._gateway.trend_start(Scale.HOUR)
        if start is None or _as_utc_hour(start) != hour:
            _LOGGER.debug("Sense returned %s when asked for hour %s", start, hour)
            return None
        values = {
            CONSUMPTION_ID: self._gateway.get_stat(Scale.HOUR, CONSUMPTION_ID),
            PRODUCTION_ID: self._gateway.get_stat(Scale.HOUR, PRODUCTION_ID),
            NET_PRODUCTION_ID: self._gateway.get_stat(Scale.HOUR, NET_PRODUCTION_ID),
        }
        reading = self._netted_reading(hour)
        if settled:
            self._netted[hour] = reading
            return values
        return self._with_grid(hour, values, {**self._netted, hour: reading})

    def _netted_reading(self, hour: datetime) -> float:
        """Return the day's netted grid energy as of the hour just fetched."""
        if (reading := self._netted.get(hour)) is not None:
            return reading
        reading = sum(
            self._gateway.get_stat(Scale.HOUR, variant) for variant in NETTED_VARIANTS
        ) / len(NETTED_VARIANTS)
        day_start = self._day_start(hour)
        same_day = [
            other for other in self._netted if self._day_start(other) == day_start
        ]
        # Rounding can make the reading dip, and an hour backfilled late must not
        # take energy the hours after it already have.
        if earlier := [other for other in same_day if other < hour]:
            reading = max(reading, self._netted[max(earlier)])
        if later := [other for other in same_day if other > hour]:
            reading = min(reading, self._netted[min(later)])
        return reading

    def _spread_day_snapshot(self, read: list[datetime]) -> None:
        """Spread a day's first netted reading over the hours that share it.

        Sense reports the day's netted energy as of the fetch, so hours fetched
        together read the same value. Without an earlier reading from that day, it is
        shared evenly by every hour of the day up to the last of them.
        """
        fresh = set(read)
        for hour in read:
            day_start = self._day_start(hour)
            same_day = sorted(
                other for other in self._netted if self._day_start(other) == day_start
            )
            if same_day[0] != hour:
                continue
            reading = self._netted[hour]
            shared: list[datetime] = []
            for other in same_day:
                if other not in fresh or self._netted[other] != reading:
                    break
                shared.append(other)
            hours_through = _hours_since(day_start, shared[-1])
            for other in shared:
                self._netted[other] = (
                    reading * _hours_since(day_start, other) / hours_through
                )

    def _with_grid(
        self, hour: datetime, values: dict[str, float], netted: Mapping[datetime, float]
    ) -> dict[str, float]:
        """Return the hour's values with its grid import and export added."""
        net = values[NET_PRODUCTION_ID]
        hidden = self._hidden_grid_energy(hour, netted)
        return {
            **values,
            TO_GRID_ID: max(0.0, net) + hidden,
            FROM_GRID_ID: max(0.0, -net) + hidden,
        }

    def _hidden_grid_energy(
        self, hour: datetime, netted: Mapping[datetime, float]
    ) -> float:
        """Return the grid energy that flowed each way within the hour.

        That is how much the day's netted energy grew since the hour before it was
        fetched. Without an earlier reading from the same day, the hour gets an even
        share of the day so far.
        """
        day_start = self._day_start(hour)
        reading = netted[hour]
        if earlier := [
            other
            for other in netted
            if other < hour and self._day_start(other) == day_start
        ]:
            return max(0.0, reading - netted[max(earlier)])
        return reading / _hours_since(day_start, hour)

    def _day_start(self, hour: datetime) -> datetime:
        """Return the start of the monitor's local day containing hour."""
        time_zone = (
            dt_util.get_time_zone(name) if (name := self._gateway.time_zone) else None
        ) or dt_util.get_default_time_zone()
        return dt_util.as_utc(hour.astimezone(time_zone).replace(hour=0))

    async def _async_import_hours(
        self, hours: list[datetime], hourly: dict[datetime, dict[str, float]]
    ) -> datetime | None:
        """Import the given consecutive hours for every target, if there are any.

        Returns the last hour every target is done with, or None without targets.
        """
        if not (targets := self._targets()):
            return None

        recorder = get_instance(self._hass)
        # Read only after the recorder has committed the previous import.
        await recorder.async_block_till_done()
        units, anchors, existing, changes = await recorder.async_add_executor_job(
            self._read_statistics,
            set(targets),
            hours[0],
            hours[-1] + timedelta(hours=1),
        )
        return self._write(targets, hours, hourly, units, anchors, existing, changes)

    def _targets(self) -> dict[str, tuple[Scale, str]]:
        """Return the entity ID of each taken-over sensor and what it reports.

        Resolved through the registry so renamed entities are followed. A sensor that
        is not registered yet is picked up on a later run; one that is disabled or
        excluded from the recorder is skipped.
        """
        registry = er.async_get(self._hass)
        monitor_id = self._gateway.sense_monitor_id
        targets: dict[str, tuple[Scale, str]] = {}
        for scale, scale_name in TRENDS_SENSOR_TYPES.items():
            for variant in STATISTIC_VARIANTS:
                unique_id = f"{monitor_id}-{scale_name.lower()}-{variant}"
                entity_id = registry.async_get_entity_id(
                    SENSOR_DOMAIN, DOMAIN, unique_id
                )
                if entity_id is None:
                    continue
                entry = registry.async_get(entity_id)
                if entry is None or entry.disabled:
                    continue
                if not is_entity_recorded(self._hass, entity_id):
                    continue
                targets[entity_id] = (scale, variant)
        return targets

    def _read_statistics(
        self, entity_ids: set[str], window_start: datetime, window_end: datetime
    ) -> tuple[
        dict[str, str],
        dict[str, tuple[float, float]],
        dict[str, dict[float, StatisticsRow]],
        dict[str, dict[float, float]],
    ]:
        """Return what the recorder holds for the entities around the window.

        That is each entity's unit, the start and sum of its last row before the
        window, its rows in the window and its short-term change in each hour.
        """
        units: dict[str, str] = {}
        for entity_id, (_, metadata) in get_metadata(
            self._hass, statistic_ids=entity_ids
        ).items():
            unit = metadata["unit_of_measurement"]
            if unit is not None and unit in EnergyConverter.VALID_UNITS:
                units[entity_id] = unit

        anchors: dict[str, tuple[float, float]] = {}
        window_start_ts = window_start.timestamp()
        number_of_stats = (
            round((_as_utc_hour(dt_util.utcnow()) - window_start) / timedelta(hours=1))
            + 2
        )
        for entity_id in units:
            rows = get_last_statistics(
                self._hass, number_of_stats, entity_id, False, {"sum"}
            )
            previous = {
                row["start"]: total
                for row in rows.get(entity_id, [])
                if row["start"] < window_start_ts
                and (total := row.get("sum")) is not None
            }
            if previous:
                anchor_start = max(previous)
                anchors[entity_id] = (anchor_start, previous[anchor_start])

        existing: dict[str, dict[float, StatisticsRow]] = {}
        changes: dict[str, dict[float, float]] = {}
        for unit in set(units.values()):
            window_rows = statistics_during_period(
                self._hass,
                window_start,
                window_end,
                {
                    entity_id
                    for entity_id, entity_unit in units.items()
                    if entity_unit == unit
                },
                "hour",
                {EnergyConverter.UNIT_CLASS: unit},
                {"last_reset", "state", "sum"},
            )
            for entity_id, entity_rows in window_rows.items():
                existing[entity_id] = {row["start"]: row for row in entity_rows}
            short_term_rows = statistics_during_period(
                self._hass,
                window_start,
                window_end,
                {
                    entity_id
                    for entity_id, entity_unit in units.items()
                    if entity_unit == unit
                },
                "5minute",
                {EnergyConverter.UNIT_CLASS: unit},
                {"change"},
            )
            for entity_id, entity_rows in short_term_rows.items():
                hourly_change = changes.setdefault(entity_id, {})
                for row in entity_rows:
                    if (change := row.get("change")) is None:
                        continue
                    hour = _as_utc_hour(dt_util.utc_from_timestamp(row["start"]))
                    hour_ts = hour.timestamp()
                    hourly_change[hour_ts] = hourly_change.get(hour_ts, 0.0) + change
        return units, anchors, existing, changes

    def _write(
        self,
        targets: dict[str, tuple[Scale, str]],
        window: list[datetime],
        hourly: dict[datetime, dict[str, float]],
        units: dict[str, str],
        anchors: dict[str, tuple[float, float]],
        existing: dict[str, dict[float, StatisticsRow]],
        changes: dict[str, dict[float, float]],
    ) -> datetime:
        """Import the window for every target, each continuing its own sum.

        Returns the last hour of the window that every target is done with.
        """
        newest = window[-1]
        written_until = newest
        for entity_id, (scale, variant) in targets.items():
            # After a reset the period-to-date value no longer describes the hour.
            period_start = self._gateway.trend_start(scale)
            period_reset = (
                period_start is not None and dt_util.as_utc(period_start) > newest
            )
            if (unit := units.get(entity_id)) is None:
                continue
            if not (compiled := existing.get(entity_id)):
                # The recorder has not compiled any of the window yet.
                written_until = min(written_until, window[0] - timedelta(hours=1))
                continue
            compiled_until = max(compiled)
            convert = EnergyConverter.converter_factory(
                UnitOfEnergy.KILO_WATT_HOUR, unit
            )
            running = 0.0
            if (anchor := anchors.get(entity_id)) is not None:
                anchor_start, running = anchor
                if anchor_start != (window[0] - timedelta(hours=1)).timestamp():
                    continue
            recorded_change = changes.get(entity_id, {})
            rows: list[StatisticData] = []
            for hour in window:
                if hour.timestamp() > compiled_until:
                    break
                previous = compiled.get(hour.timestamp(), StatisticsRow())
                if (values := hourly.get(hour)) is not None:
                    running += convert(values[variant])
                elif (change := recorded_change.get(hour.timestamp())) is not None:
                    # Keep the recorder's own change for an hour Sense has no data for.
                    running += change
                else:
                    # A rewritten prefix would push its correction into the next row.
                    rows = []
                    written_until = min(written_until, window[0] - timedelta(hours=1))
                    break
                row = StatisticData(start=hour, sum=running)
                if (last_reset := previous.get("last_reset")) is not None:
                    row["last_reset"] = dt_util.utc_from_timestamp(last_reset)
                state = (
                    convert(self._gateway.get_stat(scale, variant))
                    if hour == newest and values is not None and not period_reset
                    else previous.get("state")
                )
                if state is not None:
                    row["state"] = state
                rows.append(row)
            if rows:
                async_import_statistics(self._hass, _metadata(entity_id, unit), rows)
                written_until = min(written_until, rows[-1]["start"])
        return written_until
