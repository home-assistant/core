"""Importer for the Elvia integration."""

from datetime import datetime, timedelta
import math
from typing import TYPE_CHECKING, cast

from elvia import Elvia, error as ElviaError

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN, LOGGER

if TYPE_CHECKING:
    from elvia.types.meter_value_types import MeterValueTimeSeries

    from homeassistant.core import HomeAssistant


class ElviaImporter:
    """Class to import data from Elvia."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_token: str,
        metering_point_id: str,
    ) -> None:
        """Initialize."""
        self.hass = hass
        self.client = Elvia(meter_value_token=api_token).meter_value()
        self.metering_point_id = metering_point_id

    async def _fetch_hourly_data(
        self,
        since: datetime,
        until: datetime,
    ) -> list[MeterValueTimeSeries]:
        """Fetch hourly data."""
        start_time = since.isoformat()
        end_time = until.isoformat()
        LOGGER.debug("Fetching hourly data  %s - %s", start_time, end_time)
        all_data = await self.client.get_meter_values(
            start_time=start_time,
            end_time=end_time,
            metering_point_ids=[self.metering_point_id],
        )
        return all_data["meteringpoints"][0]["metervalue"]["timeSeries"]

    async def _fetch_window(
        self,
        since: datetime,
        until: datetime,
        raise_on_latest: bool,
    ) -> list[MeterValueTimeSeries]:
        """Fetch a window, starting it at the contract start if needed.

        Elvia answers 401 for periods before the customer contract started
        and does not expose the contract start date, so when the window is
        rejected the first accepted hour is found with one-hour probes, and
        the window is fetched again from that hour. If even the last hour is
        rejected, the token is invalid when raise_on_latest is set, otherwise
        the window predates the contract and has no data.
        """
        try:
            return await self._fetch_hourly_data(since=since, until=until)
        except ElviaError.AuthError:
            pass

        async def accepted(hour: int) -> bool:
            start = since + timedelta(hours=hour)
            try:
                await self._fetch_hourly_data(
                    since=start, until=min(start + timedelta(hours=1), until)
                )
            except ElviaError.AuthError:
                return False
            return True

        hours = math.ceil((until - since) / timedelta(hours=1))
        if not await accepted(hours - 1):
            if raise_on_latest:
                raise ElviaError.AuthError(
                    "No access to the most recent meter values", 401, {}, ""
                )
            LOGGER.debug("No access to data from %s, skipping", since)
            return []
        low, high = 0, hours - 1
        while low < high:
            middle = (low + high) // 2
            if await accepted(middle):
                high = middle
            else:
                low = middle + 1
        start = since + timedelta(hours=low)
        LOGGER.debug("No access to data before %s, starting there", start)
        return await self._fetch_hourly_data(since=start, until=until)

    async def import_meter_values(self) -> None:
        """Import meter values."""
        statistics: list[StatisticData] = []
        statistic_id = f"{DOMAIN}:{self.metering_point_id}_consumption"
        last_stats = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics,
            self.hass,
            1,
            statistic_id,
            True,
            {"sum"},
        )

        if not last_stats:
            # First time we insert 3 years of data (if available)
            hourly_data: list[MeterValueTimeSeries] = []
            # Windows start on whole UTC hours, so the contract start search
            # probes clock hours, and the newest window runs until now, so its
            # last probe covers the current hour
            now = dt_util.utcnow()
            until = now.replace(minute=0, second=0, microsecond=0)
            # Any other error fails the whole first import instead of skipping
            # the year, because later imports only fetch data after the
            # newest saved hour and would never fill that gap
            for year in (3, 2, 1):
                hourly_data.extend(
                    await self._fetch_window(
                        since=until - timedelta(days=365 * year),
                        until=(
                            now
                            if year == 1
                            else until - timedelta(days=365 * (year - 1))
                        ),
                        raise_on_latest=year == 1,
                    )
                )

            if hourly_data is None or len(hourly_data) == 0:
                LOGGER.error("No data available for the metering point")
                return
            last_stats_time = None
            _sum = 0.0
        else:
            try:
                hourly_data = await self._fetch_hourly_data(
                    since=dt_util.utc_from_timestamp(
                        last_stats[statistic_id][0]["end"]
                    ),
                    until=dt_util.utcnow(),
                )
            except ElviaError.AuthError:
                raise
            except ElviaError.ElviaException as err:
                LOGGER.error("Error fetching data: %s", err)
                return

            if (
                hourly_data is None
                or len(hourly_data) == 0
                or not hourly_data[-1]["verified"]
                or (from_time := dt_util.parse_datetime(hourly_data[0]["startTime"]))
                is None
            ):
                return

            curr_stat = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                from_time - timedelta(hours=1),
                None,
                {statistic_id},
                "hour",
                None,
                {"sum"},
            )
            first_stat = curr_stat[statistic_id][0]
            _sum = cast(float, first_stat["sum"])
            last_stats_time = first_stat["start"]

        last_stats_time_dt = (
            dt_util.utc_from_timestamp(last_stats_time) if last_stats_time else None
        )

        for entry in hourly_data:
            from_time = dt_util.parse_datetime(entry["startTime"])
            if from_time is None or (
                last_stats_time_dt is not None and from_time <= last_stats_time_dt
            ):
                continue

            _sum += entry["value"]

            statistics.append(
                StatisticData(start=from_time, state=entry["value"], sum=_sum)
            )

        async_add_external_statistics(
            hass=self.hass,
            metadata=StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{self.metering_point_id} Consumption",
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            ),
            statistics=statistics,
        )
        LOGGER.debug("Imported %s statistics", len(statistics))
