"""Coordinator for the mill component."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
import logging
from random import randint
from typing import Any, cast, override

from aiohttp import ClientError, ClientResponseError
from mill import Heater, Mill
from mill_local import Mill as MillLocal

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
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN, LIMITED_HEATING_POWER

_LOGGER = logging.getLogger(__name__)

TWO_YEARS_DAYS = 2 * 365
LIMITED_HEATING_POWER_TIMEOUT = 5


class MillDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching Mill data."""

    config_entry: MillConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MillConfigEntry,
        mill_data_connection: Mill | MillLocal,
        update_interval: timedelta,
    ) -> None:
        """Initialize global Mill data updater."""
        self.mill_data_connection = mill_data_connection
        self.supports_limited_heating_power: bool | None = None

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_method=(
                self._async_update_local_data
                if isinstance(mill_data_connection, MillLocal)
                else mill_data_connection.fetch_heater_and_sensor_data
            ),
            update_interval=update_interval,
        )

    async def _async_update_local_data(self) -> dict[str, Any]:
        """Fetch the control status and optional settings of a local heater."""
        conn = cast(MillLocal, self.mill_data_connection)
        data = dict(await conn.fetch_heater_and_sensor_data())
        data[LIMITED_HEATING_POWER] = await self._async_fetch_limited_heating_power(
            conn
        )
        return data

    async def _async_fetch_limited_heating_power(self, conn: MillLocal) -> int | None:
        """Probe for the power limit, then read it only while an entity uses it."""
        supported = self.supports_limited_heating_power
        if supported is False or (
            supported and LIMITED_HEATING_POWER not in self.async_contexts()
        ):
            return None
        try:
            async with asyncio.timeout(LIMITED_HEATING_POWER_TIMEOUT):
                value = await conn.fetch_limited_heating_power()
        except (ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
            if (
                supported is None
                and isinstance(err, ClientResponseError)
                and err.status == HTTPStatus.NOT_FOUND
            ):
                self.supports_limited_heating_power = False
            else:
                _LOGGER.debug("Unable to read the heating power limit: %s", err)
        else:
            if type(value) is int and 10 <= value <= 100:
                self.supports_limited_heating_power = True
                return value
            _LOGGER.debug("Invalid heating power limit: %s", value)
        return None


type MillConfigEntry = ConfigEntry[MillDataUpdateCoordinator]


class MillHistoricDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """Class to manage fetching Mill historic data."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MillConfigEntry,
        *,
        mill_data_connection: Mill,
    ) -> None:
        """Initialize global Mill data updater."""
        self.mill_data_connection = mill_data_connection
        # Each installation picks its own time between 3 and 11 minutes past
        # the hour, so that they do not all request statistics from the Mill
        # API at the same moment, and stay clear of its busy first minutes.
        self._offset = timedelta(seconds=randint(180, 660))

        super().__init__(
            hass,
            _LOGGER,
            name="MillHistoricDataUpdateCoordinator",
            config_entry=config_entry,
        )

    @override
    async def _async_update_data(self) -> None:
        """Update historic data via API."""
        now = dt_util.utcnow()
        next_update = now.replace(minute=0, second=0, microsecond=0) + self._offset
        # A scheduled refresh can run up to a second early, so a time that is
        # less than a minute away counts as reached.
        if next_update - now < timedelta(minutes=1):
            next_update += timedelta(hours=1)
        self.update_interval = next_update - now

        recoder_instance = get_instance(self.hass)
        for dev_id, heater in self.mill_data_connection.devices.items():
            if not isinstance(heater, Heater):
                continue
            statistic_id = f"{DOMAIN}:energy_{slugify(dev_id)}"

            last_stats = await recoder_instance.async_add_executor_job(
                get_last_statistics, self.hass, 1, statistic_id, True, set()
            )
            if not last_stats or not last_stats.get(statistic_id):
                hourly_data = (
                    await self.mill_data_connection.fetch_historic_energy_usage(
                        dev_id, n_days=TWO_YEARS_DAYS
                    )
                )
                hourly_data = dict(sorted(hourly_data.items(), key=lambda x: x[0]))
                _sum = 0.0
                last_stats_time = None
            else:
                hourly_data = (
                    await self.mill_data_connection.fetch_historic_energy_usage(
                        dev_id,
                        n_days=(
                            now
                            - dt_util.utc_from_timestamp(
                                last_stats[statistic_id][0]["start"]
                            )
                        ).days
                        + 2,
                    )
                )
                if not hourly_data:
                    continue
                hourly_data = dict(sorted(hourly_data.items(), key=lambda x: x[0]))
                start_time = next(iter(hourly_data))
                stats = await recoder_instance.async_add_executor_job(
                    statistics_during_period,
                    self.hass,
                    start_time,
                    None,
                    {statistic_id},
                    "hour",
                    None,
                    {"sum", "state"},
                )
                stat = stats[statistic_id][0]

                _sum = cast(float, stat["sum"]) - cast(float, stat["state"])
                last_stats_time = dt_util.utc_from_timestamp(stat["start"])

            statistics = []

            for start, state in hourly_data.items():
                if state is None:
                    continue
                if (last_stats_time and start < last_stats_time) or start > now:
                    continue
                _sum += state
                statistics.append(
                    StatisticData(
                        start=start,
                        state=state,
                        sum=_sum,
                    )
                )
            metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{heater.name}",
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            )
            async_add_external_statistics(self.hass, metadata, statistics)
