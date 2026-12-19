"""Support for IRM KMI weather."""

from typing import override

from irm_kmi_api import CurrentWeatherData

from homeassistant.components.weather import (
    Forecast,
    SingleCoordinatorWeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.const import (
    CONF_UNIQUE_ID,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, ServiceResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.json import JsonValueType

from .const import DOMAIN
from .coordinator import IrmKmiConfigEntry, IrmKmiCoordinator
from .entity import IrmKmiBaseEntity
from .utils import current_radar_frame


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: IrmKmiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the weather entry."""
    async_add_entities([IrmKmiWeather(entry)])


# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


def _with_templow(forecast: Forecast, templow: float | None) -> Forecast:
    """Return a copy of the forecast with templow, swapped if above the high."""
    result: Forecast = {**forecast, "native_templow": templow}
    if (
        templow is not None
        and result["native_temperature"] is not None
        and templow > result["native_temperature"]
    ):
        result["native_templow"] = result["native_temperature"]
        result["native_temperature"] = templow
    return result


class IrmKmiWeather(
    IrmKmiBaseEntity[IrmKmiCoordinator],  # WeatherEntity
    SingleCoordinatorWeatherEntity[IrmKmiCoordinator],
):
    """Weather entity for IRM KMI weather."""

    _attr_name = None
    _attr_supported_features = (
        WeatherEntityFeature.FORECAST_DAILY
        | WeatherEntityFeature.FORECAST_TWICE_DAILY
        | WeatherEntityFeature.FORECAST_HOURLY
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_wind_speed_unit = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_native_pressure_unit = UnitOfPressure.HPA

    def __init__(self, entry: IrmKmiConfigEntry) -> None:
        """Create a new instance of the weather entity from a configuration entry."""
        coordinator = entry.runtime_data.weather
        IrmKmiBaseEntity.__init__(self, entry, coordinator)
        SingleCoordinatorWeatherEntity.__init__(self, coordinator)
        self._attr_unique_id = entry.data[CONF_UNIQUE_ID]

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return super().available

    @property
    def current_weather(self) -> CurrentWeatherData:
        """Return the current weather."""
        return self.coordinator.data.current_weather

    @property
    @override
    def condition(self) -> str | None:
        """Return the current condition."""
        return self.current_weather.get("condition")

    @property
    @override
    def native_temperature(self) -> float | None:
        """Return the temperature in native units."""
        return self.current_weather.get("temperature")

    @property
    @override
    def native_wind_speed(self) -> float | None:
        """Return the wind speed in native units."""
        return self.current_weather.get("wind_speed")

    @property
    @override
    def native_wind_gust_speed(self) -> float | None:
        """Return the wind gust speed in native units."""
        return self.current_weather.get("wind_gust_speed")

    @property
    @override
    def wind_bearing(self) -> float | str | None:
        """Return the wind bearing."""
        return self.current_weather.get("wind_bearing")

    @property
    @override
    def native_pressure(self) -> float | None:
        """Return the pressure in native units."""
        return self.current_weather.get("pressure")

    @property
    @override
    def uv_index(self) -> float | None:
        """Return the UV index."""
        return self.current_weather.get("uv_index")

    @callback
    @override
    def _async_forecast_twice_daily(self) -> list[Forecast] | None:
        """Return the daily forecast in native units."""
        forecast: list[Forecast] = list(self.coordinator.data.daily_forecast)
        return forecast

    @callback
    @override
    def _async_forecast_daily(self) -> list[Forecast] | None:
        """Return the daily forecast in native units."""
        return self.daily_forecast()

    @callback
    @override
    def _async_forecast_hourly(self) -> list[Forecast] | None:
        """Return the hourly forecast in native units."""
        return self.coordinator.data.hourly_forecast

    def daily_forecast(self) -> list[Forecast] | None:
        """Return the daily forecast in native units."""
        data: list[Forecast] = list(self.coordinator.data.daily_forecast)

        # The data in daily_forecast might contain nighttime forecast.
        # The following handles the lowest temperature
        # attribute to be displayed correctly.
        if (
            len(data) > 1
            and not data[0].get("is_daytime")
            and data[1].get("native_templow") is None
        ):
            data = [
                data[0],
                _with_templow(data[1], data[0].get("native_templow")),
                *data[2:],
            ]

        if len(data) > 0 and not data[0].get("is_daytime"):
            # Do not return duplicate days for daily forecasts.
            # Data contains duplicated days early in the morning
            if len(data) > 1 and data[0].get("datetime") == data[1].get("datetime"):
                return [f for f in data if f.get("is_daytime")]
            return data

        if (
            len(data) > 1
            and data[0].get("native_templow") is None
            and not data[1].get("is_daytime")
        ):
            data = [
                _with_templow(data[0], data[1].get("native_templow")),
                *data[1:],
            ]

        return [f for f in data if f.get("is_daytime")]

    async def async_get_forecasts_radar(
        self, include_past_forecasts: bool
    ) -> ServiceResponse:
        """Return the rain radar forecast, which only carries precipitation."""
        if not (radar_forecast := self.coordinator.data.radar_forecast):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_radar_forecast",
            )

        start = 0 if include_past_forecasts else current_radar_frame(radar_forecast)
        forecast: list[JsonValueType] = [
            {
                "datetime": frame["datetime"],
                "precipitation": frame["native_precipitation"],
                "rain_forecast_max": frame["rain_forecast_max"],
                "rain_forecast_min": frame["rain_forecast_min"],
                "might_rain": frame["might_rain"],
                "unit": frame["unit"],
            }
            for frame in radar_forecast[start:]
        ]
        return {"forecast": forecast}
