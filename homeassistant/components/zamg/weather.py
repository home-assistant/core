"""Weather entity for the zamg integration."""

from datetime import datetime, timedelta
from functools import partial
from itertools import pairwise
from typing import Literal, override

from zamg import NwpForecast, NwpForecastRecord, symbol_to_condition

from homeassistant.components.weather import (
    CoordinatorWeatherEntity,
    Forecast,
    WeatherEntityFeature,
)
from homeassistant.const import (
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import TimestampDataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    ATTRIBUTION,
    CONF_STATION_ID,
    DOMAIN,
    FORECAST_VALID_TIME,
    MANUFACTURER_URL,
)
from .coordinator import (
    ZamgConfigEntry,
    ZamgDataUpdateCoordinator,
    ZamgForecastUpdateCoordinator,
)

FORECAST_INTERVAL = timedelta(hours=1)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZamgConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the ZAMG weather platform."""
    async_add_entities([ZamgWeather(entry, entry.title, entry.data[CONF_STATION_ID])])


def _pascal_to_hectopascal(value: float | None) -> float | None:
    """Convert a pressure from Pa to hPa."""
    return None if value is None else value / 100


class ZamgWeather(
    CoordinatorWeatherEntity[
        ZamgDataUpdateCoordinator,
        TimestampDataUpdateCoordinator[None],
        ZamgForecastUpdateCoordinator,
        TimestampDataUpdateCoordinator[None],
    ]
):
    """Representation of a weather condition."""

    _attr_attribution = ATTRIBUTION
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_supported_features = WeatherEntityFeature.FORECAST_HOURLY

    def __init__(self, entry: ZamgConfigEntry, name: str, station_id: str) -> None:
        """Initialise the platform with a data instance and station name."""
        self.forecast_coordinator = entry.runtime_data.forecast_coordinator
        self._unsub_forecast_expiry: CALLBACK_TYPE | None = None
        super().__init__(
            entry.runtime_data.coordinator,
            hourly_coordinator=self.forecast_coordinator,
            hourly_forecast_valid=FORECAST_VALID_TIME,
        )
        self._attr_unique_id = station_id
        self._attr_name = name
        self.station_id = f"{station_id}"
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, station_id)},
            manufacturer=ATTRIBUTION,
            configuration_url=MANUFACTURER_URL,
            name=name,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Listen to the forecast all the time, as the condition comes from it."""
        await super().async_added_to_hass()
        self.unsub_forecast["hourly"] = self.forecast_coordinator.async_add_listener(
            partial(self._handle_forecast_update, "hourly")
        )
        self._async_schedule_forecast_expiry()
        self.async_on_remove(self._async_cancel_forecast_expiry)

    @callback
    @override
    def _async_subscription_started(
        self, forecast_type: Literal["daily", "hourly", "twice_daily"]
    ) -> None:
        """Keep the permanent forecast listener, which notifies subscribers."""

    @callback
    @override
    def _async_subscription_ended(
        self, forecast_type: Literal["daily", "hourly", "twice_daily"]
    ) -> None:
        """Keep the permanent forecast listener, which notifies subscribers."""

    @callback
    @override
    def _handle_hourly_forecast_coordinator_update(self) -> None:
        """Update the state with the condition from the new forecast."""
        self._async_schedule_forecast_expiry()
        self.async_write_ha_state()

    @callback
    def _async_cancel_forecast_expiry(self) -> None:
        """Cancel the update at the end of the forecast validity."""
        if self._unsub_forecast_expiry is not None:
            self._unsub_forecast_expiry()
            self._unsub_forecast_expiry = None

    @callback
    def _async_schedule_forecast_expiry(self) -> None:
        """Schedule an update for when the forecast becomes too old.

        Consecutive failed refreshes don't notify the listeners of the
        coordinator, so nothing else updates the state and the subscribers.
        """
        self._async_cancel_forecast_expiry()
        if (last_success := self.forecast_coordinator.last_update_success_time) is None:
            return
        self._unsub_forecast_expiry = async_track_point_in_utc_time(
            self.hass, self._async_forecast_expired, last_success + FORECAST_VALID_TIME
        )

    @callback
    def _async_forecast_expired(self, _now: datetime) -> None:
        """Remove the expired forecast from the state and the subscribers."""
        self._unsub_forecast_expiry = None
        self.async_write_ha_state()
        self.forecast_coordinator.config_entry.async_create_task(
            self.hass, self.async_update_listeners(("hourly",))
        )

    @property
    def _valid_forecast(self) -> NwpForecast | None:
        """Return the forecast, unless it could not be refreshed for too long."""
        last_success = self.forecast_coordinator.last_update_success_time
        if (
            last_success is None
            or dt_util.utcnow() - last_success >= FORECAST_VALID_TIME
        ):
            return None
        return self.forecast_coordinator.data

    @property
    def _current_forecast_record(self) -> NwpForecastRecord | None:
        """Return the forecast record for the hour in progress."""
        if (forecast := self._valid_forecast) is None:
            return None
        return forecast.current_record(dt_util.utcnow())

    @property
    @override
    def condition(self) -> str | None:
        """Return the current condition from the forecast."""
        if (forecast := self._valid_forecast) is None or (
            record := forecast.current_record(dt_util.utcnow())
        ) is None:
            return None
        return symbol_to_condition(
            record.symbol, is_daytime=forecast.is_daytime(record)
        )

    @property
    @override
    def cloud_coverage(self) -> float | None:
        """Return the current cloud coverage from the forecast."""
        if (record := self._current_forecast_record) is None:
            return None
        return record.cloud_cover

    @property
    @override
    def native_temperature(self) -> float | None:
        """Return the platform temperature."""
        try:
            if (
                value := self.coordinator.data[self.station_id]["TLAM"]["data"]
            ) is not None:
                return float(value)
            if (
                value := self.coordinator.data[self.station_id]["TL"]["data"]
            ) is not None:
                return float(value)
        except KeyError, ValueError, TypeError:
            return None
        return None

    @property
    @override
    def native_pressure(self) -> float | None:
        """Return the pressure."""
        try:
            return float(self.coordinator.data[self.station_id]["P"]["data"])
        except KeyError, ValueError, TypeError:
            return None

    @property
    @override
    def humidity(self) -> float | None:
        """Return the humidity."""
        try:
            return float(self.coordinator.data[self.station_id]["RFAM"]["data"])
        except KeyError, ValueError, TypeError:
            return None

    @property
    @override
    def native_wind_speed(self) -> float | None:
        """Return the wind speed."""
        try:
            if (
                value := self.coordinator.data[self.station_id]["FFAM"]["data"]
            ) is not None:
                return float(value)
            if (
                value := self.coordinator.data[self.station_id]["FFX"]["data"]
            ) is not None:
                return float(value)
        except KeyError, ValueError, TypeError:
            return None
        return None

    @property
    @override
    def wind_bearing(self) -> float | None:
        """Return the wind bearing."""
        try:
            if (
                value := self.coordinator.data[self.station_id]["DD"]["data"]
            ) is not None:
                return float(value)
            if (
                value := self.coordinator.data[self.station_id]["DDX"]["data"]
            ) is not None:
                return float(value)
        except KeyError, ValueError, TypeError:
            return None
        return None

    @callback
    @override
    def _async_forecast_hourly(self) -> list[Forecast] | None:
        """Return the hourly forecast, starting with the hour in progress."""
        if (forecast := self.forecast_coordinator.data) is None:
            return None
        now = dt_util.utcnow()
        forecasts: list[Forecast] = []
        # Gust and precipitation of a record cover the hour that ends at its
        # time, so the hour that starts at a record needs the next one too.
        for record, next_record in pairwise(forecast.records):
            if (
                record.valid_time + FORECAST_INTERVAL <= now
                or next_record.valid_time != record.valid_time + FORECAST_INTERVAL
            ):
                continue
            forecasts.append(
                Forecast(
                    datetime=record.valid_time.isoformat(),
                    condition=symbol_to_condition(
                        record.symbol, is_daytime=forecast.is_daytime(record)
                    ),
                    native_temperature=record.temperature,
                    humidity=record.relative_humidity,
                    native_pressure=_pascal_to_hectopascal(
                        record.mean_sea_level_pressure
                    ),
                    cloud_coverage=record.cloud_cover,
                    native_wind_speed=record.wind_speed,
                    wind_bearing=record.wind_bearing,
                    native_wind_gust_speed=next_record.wind_gust,
                    native_precipitation=next_record.precipitation,
                )
            )
        return forecasts
