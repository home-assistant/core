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
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ):
        return value

    return None


def has_measurements(data: Mapping[str, object]) -> bool:
    """Return whether supported telemetry is available."""
    return any(measurement(data.get(key)) is not None for key in SUPPORTED_MEASUREMENTS)
