"""Test adding external statistics from Mill."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from mill import Heater, Mill, Sensor
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from homeassistant.components.mill.const import CLOUD, DOMAIN
from homeassistant.components.mill.coordinator import MillHistoricDataUpdateCoordinator
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import setup_integration


async def test_mill_historic_data(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Test historic data from Mill."""

    entry = MockConfigEntry(domain=DOMAIN)

    data = {
        dt_util.parse_datetime("2024-12-03T00:00:00+01:00"): 2,
        dt_util.parse_datetime("2024-12-03T01:00:00+01:00"): 3,
        dt_util.parse_datetime("2024-12-03T02:00:00+01:00"): 4,
    }

    mill_data_connection = Mill("", "", websession=AsyncMock())
    mill_data_connection.fetch_heater_and_sensor_data = AsyncMock(return_value=None)
    mill_data_connection.devices = {"dev_id": Heater(name="heater_name")}
    mill_data_connection.fetch_historic_energy_usage = AsyncMock(return_value=data)

    statistic_id = f"{DOMAIN}:energy_dev_id"

    coordinator = MillHistoricDataUpdateCoordinator(
        hass, entry, mill_data_connection=mill_data_connection
    )
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        next(iter(data)),
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "mean", "min", "max", "last_reset", "sum"},
    )

    assert len(stats) == 1
    assert len(stats[statistic_id]) == 3
    _sum = 0
    for stat in stats[statistic_id]:
        start = dt_util.utc_from_timestamp(stat["start"])
        assert start in data
        assert stat["state"] == data[start]
        assert stat["last_reset"] is None

        _sum += data[start]
        assert stat["sum"] == _sum

    data2 = {
        dt_util.parse_datetime("2024-12-03T02:00:00+01:00"): 4.5,
        dt_util.parse_datetime("2024-12-03T03:00:00+01:00"): 5,
        dt_util.parse_datetime("2024-12-03T04:00:00+01:00"): 6,
        dt_util.parse_datetime("2024-12-03T05:00:00+01:00"): 7,
    }
    mill_data_connection.fetch_historic_energy_usage = AsyncMock(return_value=data2)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        next(iter(data)),
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "mean", "min", "max", "last_reset", "sum"},
    )
    assert len(stats) == 1
    assert len(stats[statistic_id]) == 6
    _sum = 0
    for stat in stats[statistic_id]:
        start = dt_util.utc_from_timestamp(stat["start"])
        val = data2.get(start) if start in data2 else data.get(start)
        assert val is not None
        assert stat["state"] == val
        assert stat["last_reset"] is None

        _sum += val
        assert stat["sum"] == _sum


async def test_mill_historic_data_no_heater(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test historic data from Mill."""

    entry = MockConfigEntry(domain=DOMAIN)

    data = {
        dt_util.parse_datetime("2024-12-03T00:00:00+01:00"): 2,
        dt_util.parse_datetime("2024-12-03T01:00:00+01:00"): 3,
        dt_util.parse_datetime("2024-12-03T02:00:00+01:00"): 4,
    }

    mill_data_connection = Mill("", "", websession=AsyncMock())
    mill_data_connection.fetch_heater_and_sensor_data = AsyncMock(return_value=None)
    mill_data_connection.devices = {"dev_id": Sensor(name="sensor_name")}
    mill_data_connection.fetch_historic_energy_usage = AsyncMock(return_value=data)

    statistic_id = f"{DOMAIN}:energy_dev_id"

    coordinator = MillHistoricDataUpdateCoordinator(
        hass, entry, mill_data_connection=mill_data_connection
    )
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        next(iter(data)),
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "mean", "min", "max", "last_reset", "sum"},
    )

    assert len(stats) == 0


async def test_mill_historic_data_no_data(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test historic data from Mill."""

    entry = MockConfigEntry(domain=DOMAIN)

    data = {
        dt_util.parse_datetime("2024-12-03T00:00:00+01:00"): 2,
        dt_util.parse_datetime("2024-12-03T01:00:00+01:00"): 3,
        dt_util.parse_datetime("2024-12-03T02:00:00+01:00"): 4,
    }

    mill_data_connection = Mill("", "", websession=AsyncMock())
    mill_data_connection.fetch_heater_and_sensor_data = AsyncMock(return_value=None)
    mill_data_connection.devices = {"dev_id": Heater(name="heater_name")}
    mill_data_connection.fetch_historic_energy_usage = AsyncMock(return_value=data)

    coordinator = MillHistoricDataUpdateCoordinator(
        hass, entry, mill_data_connection=mill_data_connection
    )
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    statistic_id = f"{DOMAIN}:energy_dev_id"

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        next(iter(data)),
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "mean", "min", "max", "last_reset", "sum"},
    )
    assert len(stats) == 1
    assert len(stats[statistic_id]) == 3

    mill_data_connection.fetch_historic_energy_usage = AsyncMock(return_value=None)

    coordinator = MillHistoricDataUpdateCoordinator(
        hass, entry, mill_data_connection=mill_data_connection
    )
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        next(iter(data)),
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "mean", "min", "max", "last_reset", "sum"},
    )

    assert len(stats) == 1
    assert len(stats[statistic_id]) == 3


async def test_mill_historic_data_invalid_data(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test historic data from Mill."""

    entry = MockConfigEntry(domain=DOMAIN)

    data = {
        dt_util.parse_datetime("2024-12-03T00:00:00+01:00"): None,
        dt_util.parse_datetime("2024-12-03T01:00:00+01:00"): 3,
        dt_util.parse_datetime("3024-12-03T02:00:00+01:00"): 4,
    }

    mill_data_connection = Mill("", "", websession=AsyncMock())
    mill_data_connection.fetch_heater_and_sensor_data = AsyncMock(return_value=None)
    mill_data_connection.devices = {"dev_id": Heater(name="heater_name")}
    mill_data_connection.fetch_historic_energy_usage = AsyncMock(return_value=data)

    statistic_id = f"{DOMAIN}:energy_dev_id"

    coordinator = MillHistoricDataUpdateCoordinator(
        hass, entry, mill_data_connection=mill_data_connection
    )
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        next(iter(data)),
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "mean", "min", "max", "last_reset", "sum"},
    )

    assert len(stats) == 1
    assert len(stats[statistic_id]) == 1


@pytest.mark.parametrize(
    ("now", "expected_interval"),
    [
        ("2024-12-03T12:05:00+00:00", timedelta(minutes=5)),
        ("2024-12-03T12:10:00+00:00", timedelta(hours=1)),
        ("2024-12-03T12:20:30+00:00", timedelta(minutes=49, seconds=30)),
        # A refresh that runs just before its scheduled time
        ("2024-12-03T12:09:59.500000+00:00", timedelta(hours=1, milliseconds=500)),
    ],
)
async def test_mill_historic_data_update_time(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    now: str,
    expected_interval: timedelta,
) -> None:
    """Test that historic data is fetched at the installation's own time."""
    freezer.move_to(now)
    mill_data_connection = Mill("", "", websession=AsyncMock())
    mill_data_connection.devices = {}

    with patch("homeassistant.components.mill.coordinator.randint", return_value=600):
        coordinator = MillHistoricDataUpdateCoordinator(
            hass,
            MockConfigEntry(domain=DOMAIN),
            mill_data_connection=mill_data_connection,
        )
    await coordinator._async_update_data()

    assert coordinator.update_interval == expected_interval


@pytest.mark.parametrize("connection_type", [CLOUD])
async def test_mill_historic_data_fetched_once_per_hour(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_mill_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a set up entry fetches statistics once an hour at its own time."""
    freezer.move_to("2024-12-03T12:00:00+00:00")
    with patch("homeassistant.components.mill.coordinator.randint", return_value=600):
        await setup_integration(hass, mock_config_entry)
    fetch = mock_mill_client.fetch_historic_energy_usage
    assert fetch.call_count == 1

    for moment, expected_calls in (
        ("2024-12-03T12:09:00+00:00", 1),
        ("2024-12-03T12:10:01+00:00", 2),
        ("2024-12-03T12:40:00+00:00", 2),
        ("2024-12-03T13:10:01+00:00", 3),
    ):
        freezer.move_to(moment)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert fetch.call_count == expected_calls
