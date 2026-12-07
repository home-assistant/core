"""Models for the Forecast integration."""

from dataclasses import dataclass
from datetime import datetime

from homeassistant.util.json import JsonObjectType


@dataclass(frozen=True, slots=True)
class ForecastPoint:
    """A predicted state change: from datetime the state is value, until the next point.

    A value of None means there is no prediction from datetime on.
    """

    datetime: datetime
    value: float | None

    def as_dict(self) -> JsonObjectType:
        """Return a JSON serializable representation of the point."""
        return {"datetime": self.datetime.isoformat(), "value": self.value}


@dataclass(frozen=True, slots=True)
class Forecast:
    """The forecast of a target sensor, with the points in the unit of its state."""

    entity_id: str
    provider: str
    unit_of_measurement: str | None
    points: tuple[ForecastPoint, ...]

    def as_dict(self) -> JsonObjectType:
        """Return a JSON serializable representation of the forecast."""
        return {
            "entity_id": self.entity_id,
            "provider": self.provider,
            "unit_of_measurement": self.unit_of_measurement,
            "points": [point.as_dict() for point in self.points],
        }
