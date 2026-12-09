"""Entity for the Forecast integration."""

from bisect import bisect_left
from datetime import datetime
from operator import attrgetter
from typing import final, override

from homeassistant.components.sensor import (
    AMBIGUOUS_UNITS,
    DATA_COMPONENT as SENSOR_DATA_COMPONENT,
    DOMAIN as SENSOR_DOMAIN,
    UNIT_CONVERTERS,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity

from .models import Forecast, ForecastPoint, ForecastSeries, NoForecastError

_point_datetime = attrgetter("datetime")


@callback
def async_get_target_sensor(
    hass: HomeAssistant, target: er.RegistryEntry
) -> SensorEntity | None:
    """Return the loaded sensor of a registry entry, if it can have a forecast."""
    if target.domain != SENSOR_DOMAIN:
        return None
    sensor = hass.data[SENSOR_DATA_COMPONENT].get_entity(target.entity_id)
    if sensor is None or sensor.state_class != SensorStateClass.MEASUREMENT:
        return None
    return sensor


class ForecastProviderEntity(Entity):
    """One configuration of a forecast source, asked for the forecasts of its sensors."""

    _attr_should_poll = False
    __created_at: datetime | None = None

    @property
    @final
    @override
    def state(self) -> str | None:
        """Return when the newest forecast the provider has delivered was created."""
        if self.__created_at is None:
            return None
        return self.__created_at.isoformat()

    @callback
    def has_forecast(self, target: er.RegistryEntry) -> bool:
        """Return if this provider forecasts the sensor, without building points."""
        raise NotImplementedError

    async def async_get_forecast(self, target: er.RegistryEntry) -> ForecastSeries:
        """Return the whole series of the sensor in its native unit.

        The datetimes are in UTC and strictly increasing. Return the same object
        until the data changes, and a series without points when there is no
        forecast now. Only called for a sensor that has_forecast is true for.
        """
        raise NotImplementedError

    @final
    async def async_internal_get_forecast(
        self,
        target: er.RegistryEntry,
        start_time: datetime,
        end_time: datetime | None,
    ) -> Forecast:
        """Return the points at or after start_time and before end_time.

        The points are converted to the unit of the sensor state.
        """
        if (
            sensor := async_get_target_sensor(self.hass, target)
        ) is None or not self.has_forecast(target):
            raise NoForecastError(target.entity_id)
        series = await self.async_get_forecast(target)
        if self.__created_at is None or series.created_at > self.__created_at:
            self.__created_at = series.created_at
            self.async_write_ha_state()
        points = series.points

        start = bisect_left(points, start_time, key=_point_datetime)
        end = (
            len(points)
            if end_time is None
            else bisect_left(points, end_time, lo=start, key=_point_datetime)
        )
        points = points[start:end]

        native_unit = sensor.native_unit_of_measurement
        native_unit = AMBIGUOUS_UNITS.get(native_unit, native_unit)
        unit = sensor.unit_of_measurement
        if native_unit != unit and (
            converter := UNIT_CONVERTERS.get(sensor.device_class)
        ):
            convert = converter.converter_factory_allow_none(native_unit, unit)
            points = tuple(
                ForecastPoint(point.datetime, convert(point.value)) for point in points
            )

        return Forecast(
            entity_id=target.entity_id,
            provider=self.entity_id,
            unit_of_measurement=unit,
            created_at=series.created_at,
            points=points,
        )
