"""Tests for the Forecast integration."""

from datetime import datetime, timedelta

from homeassistant.components.forecast import NumericForecastPoint


def make_points(
    start: datetime, values: list[float | None]
) -> list[NumericForecastPoint]:
    """Return hourly points from start."""
    return [
        NumericForecastPoint(start + timedelta(hours=hour), value)
        for hour, value in enumerate(values)
    ]
