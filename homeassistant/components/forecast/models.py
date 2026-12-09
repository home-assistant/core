"""Models for the Forecast integration."""

from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType

from .const import DOMAIN


class NoForecastError(HomeAssistantError):
    """The sensor has no forecast."""

    def __init__(self, entity_id: str) -> None:
        """Initialize the error."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="no_forecast",
            translation_placeholders={"entity_id": entity_id},
        )


class ForecastUnavailableError(HomeAssistantError):
    """The sensor has a forecast, but its provider is not loaded now."""

    def __init__(self, entity_id: str) -> None:
        """Initialize the error."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="forecast_unavailable",
            translation_placeholders={"entity_id": entity_id},
        )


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
class ForecastSeries:
    """The series of a target sensor from its provider, in the native unit of the sensor.

    Built when the data of the provider changes and returned on every read until then.
    """

    points: tuple[ForecastPoint, ...]
    created_at: datetime = field(default_factory=dt_util.utcnow)


@dataclass(frozen=True, slots=True)
class Forecast:
    """The forecast of a target sensor, with the points in the unit of its state."""

    entity_id: str
    provider: str
    unit_of_measurement: str | None
    created_at: datetime
    points: tuple[ForecastPoint, ...]

    def as_dict(self) -> JsonObjectType:
        """Return a JSON serializable representation of the forecast."""
        return {
            "entity_id": self.entity_id,
            "provider": self.provider,
            "unit_of_measurement": self.unit_of_measurement,
            "created_at": self.created_at.isoformat(),
            "points": [point.as_dict() for point in self.points],
        }
