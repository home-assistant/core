"""Common methods for Sense."""

from collections.abc import Generator
from dataclasses import dataclass, field
import datetime as dt
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import RecorderInstanceContextManager
from sense_energy import HourlyGridFlow, HourTrend, Scale

from homeassistant.components.recorder import Recorder
from homeassistant.components.sense.binary_sensor import SenseDevice
from homeassistant.components.sense.const import DOMAIN
from homeassistant.util import dt as dt_util

from .const import (
    DEVICE_1_DAY_ENERGY,
    DEVICE_1_ID,
    DEVICE_1_NAME,
    DEVICE_1_POWER,
    DEVICE_2_DAY_ENERGY,
    DEVICE_2_ID,
    DEVICE_2_NAME,
    DEVICE_2_POWER,
    HOURLY_ENERGY,
    MOCK_CONFIG,
    MONITOR_ID,
    PERIOD_TO_DATE,
)


@dataclass
class MockTrends:
    """The hourly trend data the mocked gateway serves."""

    # Hours the monitor has no data for, which a day's response leaves out.
    missing: set[dt.datetime] = field(default_factory=set)
    energy: dict[str, float] = field(default_factory=lambda: dict(HOURLY_ENERGY))
    # The start of the period the trend sensors report on.
    period_start: dt.datetime = dt.datetime(2024, 1, 1, 1, 1, tzinfo=dt.UTC)
    # The day's netted grid energy grows by this much per hour, as if every hour were
    # fetched right as it ended, unless netted gives the reading for the hour fetched.
    netted_per_hour: float = 0.25
    netted: dict[dt.datetime, float] = field(default_factory=dict)

    def netted_reading(self, hour: dt.datetime) -> float:
        """Return the day's netted grid energy as read with the hour."""
        if hour in self.netted:
            return self.netted[hour]
        day_start = hour.replace(hour=0)
        return self.netted_per_hour * ((hour - day_start).seconds // 3600 + 1)

    def hour_trend(self, hour: dt.datetime) -> HourTrend:
        """Return what the monitor reports for the hour."""
        return HourTrend(
            start=hour,
            consumption=self.energy["usage"],
            production=self.energy["production"],
            net_production=self.energy["net_production"],
            netted_grid=self.netted_reading(hour),
        )


@pytest.fixture
async def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Set up the recorder, which sense depends on."""


@pytest.fixture
def mock_setup_entry(recorder_mock: Recorder) -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.sense.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Mock sense config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        unique_id="test-email",
    )


@pytest.fixture
def mock_trends() -> MockTrends:
    """Return the hourly trend data the mocked gateway serves."""
    return MockTrends()


@pytest.fixture
def mock_sense(
    recorder_mock: Recorder, mock_trends: MockTrends
) -> Generator[MagicMock]:
    """Mock an ASyncSenseable object with a split foundation."""
    with patch("homeassistant.components.sense.ASyncSenseable", autospec=True) as mock:
        gateway = mock.return_value
        gateway.sense_monitor_id = MONITOR_ID
        gateway.get_monitor_data.return_value = None
        gateway.update_realtime.return_value = None
        gateway.fetch_devices.return_value = None
        gateway.update_trend_data.return_value = None

        type(gateway).active_power = PropertyMock(return_value=100)
        type(gateway).active_solar_power = PropertyMock(return_value=500)
        type(gateway).active_voltage = PropertyMock(return_value=[120, 240])
        type(gateway).time_zone = PropertyMock(return_value="UTC")

        async def get_hourly_trends(
            day: dt.datetime | None = None,
        ) -> dict[dt.datetime, HourTrend]:
            now = dt_util.utcnow()
            flow = HourlyGridFlow(gateway.time_zone)
            hour = day_start = flow.day_start(
                (day or now).replace(minute=0, second=0, microsecond=0)
            )
            trends: dict[dt.datetime, HourTrend] = {}
            while hour < now and flow.day_start(hour) == day_start:
                if hour not in mock_trends.missing:
                    trends[hour] = mock_trends.hour_trend(hour)
                hour += dt.timedelta(hours=1)
            return trends

        gateway.get_hourly_trends.side_effect = get_hourly_trends
        gateway.trend_start.side_effect = lambda scale: mock_trends.period_start
        gateway.get_stat.return_value = PERIOD_TO_DATE

        device_1 = SenseDevice(DEVICE_1_ID)
        device_1.name = DEVICE_1_NAME
        device_1.icon = "car"
        device_1.is_on = False
        device_1.power_w = DEVICE_1_POWER
        device_1.energy_kwh[Scale.DAY] = DEVICE_1_DAY_ENERGY

        device_2 = SenseDevice(DEVICE_2_ID)
        device_2.name = DEVICE_2_NAME
        device_2.icon = "stove"
        device_2.is_on = False
        device_2.power_w = DEVICE_2_POWER
        device_2.energy_kwh[Scale.DAY] = DEVICE_2_DAY_ENERGY
        type(gateway).devices = PropertyMock(return_value=[device_1, device_2])

        yield gateway
