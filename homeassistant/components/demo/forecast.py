"""Demo platform that offers a fake forecast provider."""

from datetime import timedelta
import math
from typing import override

from homeassistant.components.forecast import (
    ForecastPoint,
    ForecastProviderEntity,
    ForecastSeries,
    NoForecastError,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DOMAIN

FORECAST_HOURS = 48


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the demo forecast platform."""
    async_add_entities(
        [
            DemoForecastProvider(
                unique_id="forecast_1",
                device_id="sensor_1",
                device_name="Outside Temperature",
                target_unique_id="sensor_1",
                mean=15.6,
                amplitude=5,
            )
        ]
    )


class DemoForecastProvider(ForecastProviderEntity):
    """Provider of a made up daily cycle for a demo sensor."""

    _attr_has_entity_name = True
    _attr_name = "Forecast"

    def __init__(
        self,
        unique_id: str,
        device_id: str,
        device_name: str,
        target_unique_id: str,
        mean: float,
        amplitude: float,
    ) -> None:
        """Initialize the provider."""
        self._attr_unique_id = unique_id
        self._target_unique_id = target_unique_id
        self._mean = mean
        self._amplitude = amplitude
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=device_name,
        )
        self._series = self._create_series()

    def _create_series(self) -> ForecastSeries:
        """Create an hourly series that peaks in the afternoon."""
        start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        points = [
            ForecastPoint(
                time := start + timedelta(hours=hour),
                round(
                    self._mean
                    + self._amplitude
                    * math.sin((dt_util.as_local(time).hour - 9) / 24 * 2 * math.pi),
                    1,
                ),
            )
            for hour in range(FORECAST_HOURS)
        ]
        points.append(ForecastPoint(start + timedelta(hours=FORECAST_HOURS), None))
        return ForecastSeries(tuple(points))

    @callback
    @override
    def has_forecast(self, target: er.RegistryEntry) -> bool:
        """Return if the sensor is the one this provider forecasts."""
        return target.platform == DOMAIN and target.unique_id == self._target_unique_id

    @override
    async def async_get_forecast(self, target: er.RegistryEntry) -> ForecastSeries:
        """Return the forecast, created again when the hour has changed."""
        if not self.has_forecast(target):
            raise NoForecastError(target.entity_id)
        if dt_util.utcnow() - self._series.points[0].datetime >= timedelta(hours=1):
            self._series = self._create_series()
        return self._series
