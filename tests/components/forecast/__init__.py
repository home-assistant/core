"""Tests for the Forecast integration."""

from datetime import UTC, datetime, timedelta

from homeassistant.components.forecast import ForecastPoint, ForecastSeries

CREATED_AT = datetime(2026, 11, 12, 11, 45, tzinfo=UTC)


def make_points(start: datetime, values: list[float | None]) -> list[ForecastPoint]:
    """Return hourly points from start."""
    return [
        ForecastPoint(start + timedelta(hours=hour), value)
        for hour, value in enumerate(values)
    ]


def make_series(
    start: datetime, values: list[float | None], created_at: datetime = CREATED_AT
) -> ForecastSeries:
    """Return a series of hourly points from start."""
    return ForecastSeries(tuple(make_points(start, values)), created_at)
