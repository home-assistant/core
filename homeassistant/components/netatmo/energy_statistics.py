"""Import the hourly energy Netatmo records for Legrand gateways."""

from collections.abc import Iterator
from datetime import datetime, timedelta
import logging

import aiohttp
import pyatmo
from pyatmo.modules.module import EnergyHistoryMixin, MeasureInterval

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
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

HOUR = 3600
FIRST_IMPORT = timedelta(days=30)
# Netatmo answers with at most 1024 values, a little over 42 days of hours.
LONGEST_IMPORT = timedelta(days=40)
# Netatmo can fill in an hour late, so the last day is read again.
OVERLAP = timedelta(days=1)


def _metered_gateways(
    account: pyatmo.AsyncAccount,
) -> Iterator[tuple[pyatmo.Home, EnergyHistoryMixin]]:
    """Yield every gateway with history that has an energy meter bridged to it."""
    for home in account.homes.values():
        for module in home.modules.values():
            if (
                module.device_type == pyatmo.DeviceType.NLG
                and isinstance(module, EnergyHistoryMixin)
                and any(
                    home.modules[bridged].device_type == pyatmo.DeviceType.NLPC
                    for bridged in module.modules or []
                    if bridged in home.modules
                )
            ):
                yield home, module


async def _async_window(
    hass: HomeAssistant, statistic_id: str, now: datetime
) -> tuple[datetime, float]:
    """Return where to read from and the stored sum just before that."""
    last = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, True, {"sum"}
    )
    if not last:
        return now - FIRST_IMPORT, 0.0

    last_row = last[statistic_id][0]
    last_start = dt_util.utc_from_timestamp(last_row["start"])
    start = max(last_start - OVERLAP, now - LONGEST_IMPORT)
    if last_start < start:
        return start, last_row["sum"] or 0.0

    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start - LONGEST_IMPORT,
        start,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    before = rows.get(statistic_id)
    if not before:
        # Nothing stored just before the window: derive the earlier sum from its
        # first hour.
        rows = await get_instance(hass).async_add_executor_job(
            statistics_during_period,
            hass,
            start,
            now,
            {statistic_id},
            "hour",
            None,
            {"sum", "state"},
        )
        in_window = rows.get(statistic_id)
        if not in_window:
            return start, last_row["sum"] or 0.0
        first_row = in_window[0]
        return start, (first_row["sum"] or 0.0) - (first_row["state"] or 0.0)
    return start, before[-1]["sum"] or 0.0


async def _async_stored(
    hass: HomeAssistant, statistic_id: str, start: datetime, end: datetime
) -> dict[float, float]:
    """Return the energy already stored for each hour of the window."""
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        {statistic_id},
        "hour",
        None,
        {"state"},
    )
    return {row["start"]: row["state"] or 0.0 for row in rows.get(statistic_id, [])}


async def async_import_energy_statistics(
    hass: HomeAssistant, account: pyatmo.AsyncAccount
) -> None:
    """Add the finished hours of every metered gateway as external statistics."""
    now = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    for home, gateway in list(_metered_gateways(account)):
        statistic_id = f"{DOMAIN}:{slugify(gateway.entity_id)}_energy"
        start, total = await _async_window(hass, statistic_id, now)
        # The library keeps the previous history when an answer has no values.
        gateway.historical_data = []
        try:
            await gateway.async_update_measures(
                start_time=int(start.timestamp()),
                end_time=int(now.timestamp()),
                interval=MeasureInterval.HOUR,
            )
        except (pyatmo.ApiError, aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("Could not read the energy of %s: %s", gateway.name, err)
            continue

        energies = {
            item["startTimeUnix"]: item["Wh"] / 1000
            for item in gateway.historical_data or []
            if not item["startTimeUnix"] % HOUR
            and item["startTimeUnix"] >= start.timestamp()
            and item["endTimeUnix"] <= now.timestamp()
        }
        if not energies:
            continue

        # An hour stored before and missing now still counts towards the sums.
        energies = await _async_stored(hass, statistic_id, start, now) | energies
        statistics = []
        for hour, energy in sorted(energies.items()):
            total += energy
            statistics.append(
                StatisticData(
                    start=dt_util.utc_from_timestamp(hour), state=energy, sum=total
                )
            )

        async_add_external_statistics(
            hass,
            StatisticMetaData(
                has_sum=True,
                mean_type=StatisticMeanType.NONE,
                name=f"{home.name} {gateway.name} energy",
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            ),
            statistics,
        )
