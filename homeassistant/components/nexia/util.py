"""Utils for Nexia / Trane XL Thermostats."""

from http import HTTPStatus
from typing import overload


def is_invalid_auth_code(http_status_code: int) -> bool:
    """HTTP status codes that mean invalid auth."""
    if http_status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
        return True

    return False


@overload
def percent_conv(val: float) -> float: ...


@overload
def percent_conv(val: None) -> None: ...


@overload
def percent_conv(val: float | None) -> float | None: ...


def percent_conv(val: float | None) -> float | None:
    """Convert an actual percentage (0.0-1.0) to 0-100 scale."""
    if val is None:
        return None
    return round(val * 100.0, 1)
