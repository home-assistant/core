"""Entity for the Forecast integration."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, final, override

from homeassistant.components.sensor import (
    AMBIGUOUS_UNITS,
    UNIT_CONVERTERS,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import Event, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.util import dt as dt_util
from homeassistant.util.enum import try_parse_enum

from .const import DATA_COMPONENT, DATA_SUBSCRIPTIONS, DOMAIN
from .models import (
    Forecast,
    ForecastPoint,
    NumericForecast,
    NumericForecastPoint,
    window_points,
)


@dataclass(slots=True)
class _Series[P: ForecastPoint]:
    """The series of one target, kept on the provider entity."""

    points: tuple[P, ...]
    last_changed: datetime
    primary: bool = False

    def set_points(self, points: tuple[P, ...], now: datetime) -> None:
        """Replace the points."""
        self.points = points
        self.last_changed = now


@dataclass(slots=True)
class _NumericSeries(_Series[NumericForecastPoint]):
    """The series of one target, with the unit its points were written in."""

    unit: str | None = None
    converted: tuple[NumericForecastPoint, ...] | None = None
    converted_unit: str | None = None

    @override
    def set_points(
        self, points: tuple[NumericForecastPoint, ...], now: datetime
    ) -> None:
        """Replace the points."""
        super().set_points(points, now)
        self.converted = None


def _same_ignoring_past[P: ForecastPoint](
    points: tuple[P, ...], stored: tuple[P, ...]
) -> bool:
    """Return if points equal stored, or stored with leading past points dropped.

    Dropped points are past when the first kept point is already in effect.
    """
    if points == stored:
        return True
    if not points or len(points) >= len(stored):
        return False
    return (
        points[0].datetime <= dt_util.utcnow()
        and stored[len(stored) - len(points) :] == points
    )


class ForecastProviderEntity[P: ForecastPoint](Entity):
    """One configuration of a forecast source, holding its series in memory.

    A target is an entity the provider was told to serve with async_add_target. It is
    referenced by the id of its entity registry entry, which stays the same when its
    entity id changes.
    """

    _attr_should_poll = False

    _forecast_cls: type[Forecast[P]]
    _series_cls: type[_Series[P]] = _Series
    # Both keyed by the entity registry id of the target
    _series: dict[str, _Series[P]]
    _subscription_counts: dict[str, int]
    __last_change: str | None = None

    @property
    @final
    @override
    def state(self) -> str | None:
        """Return when a series of any target last changed."""
        return self.__last_change

    @override
    async def async_internal_added_to_hass(self) -> None:
        """Call when the entity is added to hass."""
        await super().async_internal_added_to_hass()
        self._series = {}
        self._subscription_counts = {}
        self.async_on_remove(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_handle_registry_updated
            )
        )

    @override
    async def async_internal_will_remove_from_hass(self) -> None:
        """Call when the entity is about to be removed from hass."""
        await super().async_internal_will_remove_from_hass()
        self._series.clear()
        self.hass.data[DATA_SUBSCRIPTIONS].async_update_all()

    @callback
    def async_add_target(
        self, target_registry_id: str, *, primary: bool = False
    ) -> None:
        """Start serving a sensor of the provider's config entry, without points.

        The primary provider of a sensor is the one consumers get by default. A
        sensor can have one.
        """
        if target_registry_id in self._series:
            return
        target_entry = er.async_get(self.hass).entities.get_entry(target_registry_id)
        config_entry = self.platform.config_entry
        if (
            target_entry is None
            or config_entry is None
            or target_entry.config_entry_id != config_entry.entry_id
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="target_not_owned",
                translation_placeholders={"provider": self.entity_id},
            )
        if primary and any(
            provider.is_primary(target_registry_id)
            for provider in self.hass.data[DATA_COMPONENT].entities
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="target_has_primary",
                translation_placeholders={
                    "provider": self.entity_id,
                    "entity_id": target_entry.entity_id,
                },
            )
        self._series[target_registry_id] = self._series_cls(
            (), dt_util.utcnow(), primary
        )
        self.hass.data[DATA_SUBSCRIPTIONS].async_update_all()

    @callback
    def _async_set_points(
        self, target_registry_id: str, points: Sequence[P], *, force: bool = False
    ) -> None:
        """Replace the points of an added target.

        Writing points that are already stored changes nothing, unless forced.
        """
        new_points = tuple(
            point
            if point.datetime.tzinfo is UTC
            else replace(point, datetime=dt_util.as_utc(point.datetime))
            for point in points
        )
        series = self._series[target_registry_id]
        if not force and _same_ignoring_past(new_points, series.points):
            return
        series.set_points(new_points, dt_util.utcnow())
        self.__last_change = series.last_changed.isoformat()
        self.async_write_ha_state()
        if (
            target_entry := er.async_get(self.hass).entities.get_entry(
                target_registry_id
            )
        ) is not None:
            self.hass.data[DATA_SUBSCRIPTIONS].async_update(target_entry.entity_id)

    @callback
    def async_remove_target(self, target_registry_id: str) -> None:
        """Stop serving a target."""
        self._series.pop(target_registry_id, None)
        self.hass.data[DATA_SUBSCRIPTIONS].async_update_all()

    @property
    def target_registry_ids(self) -> frozenset[str]:
        """Return the entity registry ids of the added targets."""
        return frozenset(self._series)

    def is_primary(self, target_registry_id: str) -> bool:
        """Return if the provider added a target as its primary provider."""
        return (
            series := self._series.get(target_registry_id)
        ) is not None and series.primary

    def has_subscribers(self, target_registry_id: str) -> bool:
        """Return if the forecast of a target is delivered to a subscriber."""
        return target_registry_id in self._subscription_counts

    @callback
    def async_add_subscription(self, target_registry_id: str) -> None:
        """Count a subscription the forecast of a target is delivered to."""
        count = self._subscription_counts.get(target_registry_id, 0)
        self._subscription_counts[target_registry_id] = count + 1
        if not count:
            self._async_subscription_started(target_registry_id)

    @callback
    def async_remove_subscription(self, target_registry_id: str) -> None:
        """Stop counting a subscription the forecast of a target was delivered to."""
        if count := self._subscription_counts[target_registry_id] - 1:
            self._subscription_counts[target_registry_id] = count
            return
        del self._subscription_counts[target_registry_id]
        self._async_subscription_ended(target_registry_id)

    def _async_subscription_started(self, target_registry_id: str) -> None:
        """Call when a target gets its first subscriber."""

    def _async_subscription_ended(self, target_registry_id: str) -> None:
        """Call when a target loses its last subscriber."""

    @callback
    def async_can_forecast(self, target_entry: er.RegistryEntry) -> bool:
        """Return if the provider can give a forecast for the target right now."""
        return (
            (series := self._series.get(target_entry.id)) is not None
            and (entity := self._target_entity(target_entry)) is not None
            and self._fits_target(series, entity)
        )

    @callback
    def async_get_last_changed(self, target_entry: er.RegistryEntry) -> datetime:
        """Return when the series of a served target last changed."""
        return self._series[target_entry.id].last_changed

    @callback
    def async_get_forecast(
        self, target_entry: er.RegistryEntry, start_time: datetime, end_time: datetime
    ) -> Forecast[P]:
        """Return the forecast of a served target, in the unit of its state."""
        series = self._series[target_entry.id]
        entity = self._target_entity(target_entry)
        if TYPE_CHECKING:
            assert entity is not None
        points = self._state_points(series, entity)
        return self._forecast_cls(
            entity_id=target_entry.entity_id,
            provider=self.entity_id,
            unit_of_measurement=entity.unit_of_measurement,
            points=window_points(points, start_time, end_time),
            last_changed=series.last_changed,
        )

    def _target_entity(self, target_entry: er.RegistryEntry) -> Entity | None:
        """Return the loaded entity of a target."""
        if (
            component := self.hass.data[DATA_INSTANCES].get(target_entry.domain)
        ) is None:
            return None
        return component.get_entity(target_entry.entity_id)

    def _fits_target(self, series: _Series[P], entity: Entity) -> bool:
        """Return if the series can be served as the forecast of the entity."""
        raise NotImplementedError

    def _state_points(self, series: _Series[P], entity: Entity) -> tuple[P, ...]:
        """Return the points of a series as they fit the state of the entity."""
        return series.points

    @callback
    def _async_handle_registry_updated(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Drop the targets that were removed from the registry."""
        if event.data["action"] != "remove":
            return
        entities = er.async_get(self.hass).entities
        for target_registry_id in list(self._series):
            if entities.get_entry(target_registry_id) is None:
                self.async_remove_target(target_registry_id)


class NumericForecastProviderEntity(ForecastProviderEntity[NumericForecastPoint]):
    """A provider of numeric forecasts."""

    _forecast_cls = NumericForecast
    _series_cls = _NumericSeries

    @callback
    def async_set_forecast(
        self,
        target_registry_id: str,
        points: Sequence[NumericForecastPoint],
        unit_of_measurement: str | None,
    ) -> None:
        """Replace the series of an added target.

        The points are in unit_of_measurement and are converted to the unit of the
        target state when read. An empty sequence clears the series.
        """
        unit = AMBIGUOUS_UNITS.get(unit_of_measurement, unit_of_measurement)
        series = self._series[target_registry_id]
        if TYPE_CHECKING:
            assert isinstance(series, _NumericSeries)
        # Stored points in another unit are other values
        force = series.unit != unit and bool(series.points)
        series.unit = unit
        self._async_set_points(target_registry_id, points, force=force)

    @override
    def _fits_target(
        self, series: _Series[NumericForecastPoint], entity: Entity
    ) -> bool:
        """Return if the entity is a measurement in a unit the series converts to."""
        if TYPE_CHECKING:
            assert isinstance(series, _NumericSeries)
        if (
            not isinstance(entity, SensorEntity)
            or entity.state_class != SensorStateClass.MEASUREMENT
        ):
            return False
        unit = entity.unit_of_measurement
        if series.unit == unit:
            return True
        converter = UNIT_CONVERTERS.get(
            try_parse_enum(SensorDeviceClass, entity.device_class)
        )
        return (
            converter is not None
            and series.unit in converter.VALID_UNITS
            and unit in converter.VALID_UNITS
        )

    @override
    def _state_points(
        self, series: _Series[NumericForecastPoint], entity: Entity
    ) -> tuple[NumericForecastPoint, ...]:
        """Return the points converted to the unit of the entity state."""
        if TYPE_CHECKING:
            assert isinstance(series, _NumericSeries)
        unit = entity.unit_of_measurement
        if series.unit == unit:
            return series.points
        if series.converted is None or series.converted_unit != unit:
            converter = UNIT_CONVERTERS[
                try_parse_enum(SensorDeviceClass, entity.device_class)
            ]
            convert = converter.converter_factory_allow_none(series.unit, unit)
            series.converted = tuple(
                replace(point, value=convert(point.value)) for point in series.points
            )
            series.converted_unit = unit
        return series.converted
