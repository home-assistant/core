"""Models for the Forecast integration."""

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime
from operator import attrgetter
from typing import override

from homeassistant.util.json import JsonObjectType

_point_datetime = attrgetter("datetime")


@dataclass(frozen=True, slots=True)
class ForecastPoint:
    """A predicted state change at datetime; subclasses add the value."""

    datetime: datetime

    def as_dict(self) -> JsonObjectType:
        """Return a JSON serializable representation of the point."""
        return {"datetime": self.datetime.isoformat()}


@dataclass(frozen=True, slots=True)
class NumericForecastPoint(ForecastPoint):
    """The value holds from datetime until the next point.

    A value of None means there is no prediction from datetime on.
    """

    value: float | None

    @override
    def as_dict(self) -> JsonObjectType:
        """Return a JSON serializable representation of the point."""
        return {"datetime": self.datetime.isoformat(), "value": self.value}


@dataclass(frozen=True, slots=True)
class Forecast[P: ForecastPoint]:
    """One series of a target sensor from one provider, as returned to consumers."""

    entity_id: str
    provider: str
    unit_of_measurement: str | None
    points: tuple[P, ...]
    last_changed: datetime

    def as_dict(self) -> JsonObjectType:
        """Return a JSON serializable representation of the forecast."""
        return {
            "entity_id": self.entity_id,
            "provider": self.provider,
            "unit_of_measurement": self.unit_of_measurement,
            "points": [point.as_dict() for point in self.points],
            "last_changed": self.last_changed.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class NumericForecast(Forecast[NumericForecastPoint]):
    """A forecast of numeric points."""


def window_points[P: ForecastPoint](
    points: tuple[P, ...], start_time: datetime, end_time: datetime
) -> tuple[P, ...]:
    """Return the points at or after start_time and before end_time."""
    start = bisect_left(points, start_time, key=_point_datetime)
    end = bisect_left(points, end_time, lo=start, key=_point_datetime)
    return points[start:end]
