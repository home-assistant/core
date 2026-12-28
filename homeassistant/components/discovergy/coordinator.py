"""DataUpdateCoordinator for the Discovergy integration."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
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
from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

from .const import DOMAIN, ELECTRICITY_ENERGY_SCALE, GAS_VOLUME_SCALE

_LOGGER = logging.getLogger(__name__)

type DiscovergyConfigEntry = ConfigEntry[list[DiscovergyUpdateCoordinator]]

_INITIAL_BACKFILL = timedelta(days=365)
# Longest interval the API accepts for one_hour readings
_MAX_FETCH_WINDOW = timedelta(days=93)


@dataclass(frozen=True, kw_only=True)
class _StatisticDescription:
    """Describe a counter imported as external statistic."""

    key: str
    suffix: str
    name: str
    scale: int
    unit_class: str
    unit: str


@dataclass(kw_only=True)
class _CounterState:
    """Last imported hour of a counter."""

    statistic_id: str
    last_start: datetime | None
    last_value: float | None
    total: float


_STATISTICS: dict[str, tuple[_StatisticDescription, ...]] = {
    "ELECTRICITY": (
        _StatisticDescription(
            key="energy",
            suffix="energy",
            name="consumption",
            scale=ELECTRICITY_ENERGY_SCALE,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit=UnitOfEnergy.KILO_WATT_HOUR,
        ),
        _StatisticDescription(
            key="energyOut",
            suffix="energy_out",
            name="production",
            scale=ELECTRICITY_ENERGY_SCALE,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit=UnitOfEnergy.KILO_WATT_HOUR,
        ),
    ),
    "GAS": (
        _StatisticDescription(
            key="volume",
            suffix="volume",
            name="consumption",
            scale=GAS_VOLUME_SCALE,
            unit_class=VolumeConverter.UNIT_CLASS,
            unit=UnitOfVolume.CUBIC_METERS,
        ),
    ),
}


def _get_last_statistics(
    hass: HomeAssistant, statistic_ids: list[str]
) -> dict[str, list[StatisticsRow]]:
    """Return the last statistic row of each statistic id."""
    last_stats: dict[str, list[StatisticsRow]] = {}
    for statistic_id in statistic_ids:
        last_stats |= get_last_statistics(hass, 1, statistic_id, True, {"state", "sum"})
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
        self._statistics_hour: datetime | None = None
        self._statistics_scan_start: datetime | None = None
        self._statistics_task: asyncio.Task[None] | None = None
        self._statistics_unavailable = False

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

        # A new hourly reading can only exist once the meter reports a new hour
        hour = reading.time.replace(minute=0, second=0, microsecond=0)
        if hour != self._statistics_hour and (
            self._statistics_task is None or self._statistics_task.done()
        ):
            self._statistics_hour = hour
            self._statistics_task = self.config_entry.async_create_background_task(
                self.hass,
                self._async_import_statistics(reading),
                f"discovergy statistics {self.meter.meter_id}",
            )

        return reading

    @property
    def has_statistics(self) -> bool:
        """Return if the meter type has counters imported as statistics."""
        return self.meter.measurement_type in _STATISTICS

    def _statistic_id(self, description: _StatisticDescription) -> str:
        """Return the external statistic id of a counter."""
        serial = self.meter.full_serial_number.lower().replace("-", "_")
        return f"{DOMAIN}:{serial}_{description.suffix}"

    async def _async_import_statistics(self, reading: Reading) -> None:
        """Import hourly statistics of all counters the meter reports."""
        descriptions = [
            description
            for description in _STATISTICS.get(self.meter.measurement_type, ())
            if description.key in reading.values
        ]
        if not descriptions:
            return

        statistic_ids = [self._statistic_id(d) for d in descriptions]
        last_stats = await get_instance(self.hass).async_add_executor_job(
            _get_last_statistics, self.hass, statistic_ids
        )

        states: dict[str, _CounterState] = {}
        for description, statistic_id in zip(descriptions, statistic_ids, strict=True):
            if rows := last_stats.get(statistic_id):
                states[description.key] = _CounterState(
                    statistic_id=statistic_id,
                    last_start=dt_util.utc_from_timestamp(rows[0]["start"]),
                    last_value=rows[0]["state"],
                    total=rows[0]["sum"] or 0.0,
                )
            else:
                states[description.key] = _CounterState(
                    statistic_id=statistic_id,
                    last_start=None,
                    last_value=None,
                    total=0.0,
                )

        now = dt_util.utcnow()
        start = self._fetch_start(states.values(), now)
        while start < now:
            end = min(start + _MAX_FETCH_WINDOW, now)
            try:
                readings = await self.discovergy_client.meter_readings(
                    meter_id=self.meter.meter_id,
                    start_time=start,
                    end_time=end,
                    resolution=Resolution.ONE_HOUR,
                )
            except InvalidLogin, HTTPError, DiscovergyClientError:
                _LOGGER.debug(
                    "Failed to fetch hourly readings of meter %s",
                    self.meter.meter_id,
                    exc_info=True,
                )
                if not self._statistics_unavailable:
                    self._statistics_unavailable = True
                    _LOGGER.info(
                        "Hourly readings of meter %s are unavailable, the statistics"
                        " import will be retried",
                        self.meter.meter_id,
                    )
                return
            if self._statistics_unavailable:
                self._statistics_unavailable = False
                _LOGGER.info(
                    "Hourly readings of meter %s are available again",
                    self.meter.meter_id,
                )
            for description in descriptions:
                self._add_statistics(description, states[description.key], readings)
            self._statistics_scan_start = end.replace(
                minute=0, second=0, microsecond=0
            ) + timedelta(hours=1)
            start = end

    def _fetch_start(self, states: Iterable[_CounterState], now: datetime) -> datetime:
        """Return the time of the oldest hourly reading still needed."""
        first_import = (
            now.replace(minute=0, second=0, microsecond=0) - _INITIAL_BACKFILL
        )
        if (
            first_measurement := self.meter.additional.get("first_measurement_time")
        ) is not None:
            first_import = max(
                first_import,
                dt_util.utc_from_timestamp(first_measurement / 1000).replace(
                    minute=0, second=0, microsecond=0
                ),
            )
        # The statistic of an hour needs the reading at the end of that hour
        # Counters without hourly readings only need the range not scanned yet
        return min(
            (self._statistics_scan_start or first_import)
            if state.last_start is None
            else state.last_start + timedelta(hours=2)
            for state in states
        )

    def _add_statistics(
        self,
        description: _StatisticDescription,
        state: _CounterState,
        readings: list[Reading],
    ) -> None:
        """Add the statistics of the hours ending at the given readings."""
        statistics: list[StatisticData] = []
        for reading in readings:
            if (raw := reading.values.get(description.key)) is None:
                continue
            value = raw / description.scale
            # The hourly reading is the counter value at the start of the hour,
            # so it closes the previous hour
            hour_start = reading.time - timedelta(hours=1)
            if state.last_start is not None and hour_start <= state.last_start:
                continue
            if state.last_value is None:
                state.last_value = value
                state.last_start = hour_start
                continue
            if value >= state.last_value:
                state.total += value - state.last_value
            # A decreasing counter is a meter correction; only the new baseline counts
            state.last_value = value
            state.last_start = hour_start
            statistics.append(
                StatisticData(start=hour_start, state=value, sum=state.total)
            )

        if not statistics:
            return

        location = self.meter.location
        async_add_external_statistics(
            self.hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=(
                    f"{self.meter.measurement_type.capitalize()}"
                    f" {location.street} {location.street_number}"
                    f" {description.name}"
                ),
                source=DOMAIN,
                statistic_id=state.statistic_id,
                unit_class=description.unit_class,
                unit_of_measurement=description.unit,
            ),
            statistics,
        )
