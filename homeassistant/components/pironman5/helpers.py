"""Measurement helpers for Pironman 5."""

from collections.abc import Mapping
import math

SUPPORTED_MEASUREMENTS = (
    "cpu_temperature",
    "cpu_percent",
    "memory_percent",
)


def measurement(value: object) -> float | int | None:
    """Return a finite numeric measurement."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    try:
        if math.isfinite(value):
            return value
    except OverflowError:
        return None

    return None


def has_measurements(data: Mapping[str, object]) -> bool:
    """Return whether supported telemetry is available."""
    return any(measurement(data.get(key)) is not None for key in SUPPORTED_MEASUREMENTS)
