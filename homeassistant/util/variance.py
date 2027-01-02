"""Util functions to help filter out similar results."""

from collections.abc import Callable
from datetime import datetime, timedelta
import functools
from typing import Any, overload


@overload
def ignore_variance[**_P, _N: (int, float, int | None, float | None)](
    func: Callable[_P, _N], ignored_variance: float
) -> Callable[_P, _N]: ...


@overload
def ignore_variance[**_P, _D: (datetime, datetime | None)](
    func: Callable[_P, _D], ignored_variance: timedelta
) -> Callable[_P, _D]: ...


def ignore_variance(
    func: Callable[..., Any], ignored_variance: Any
) -> Callable[..., Any]:
    """Wrap a function that returns old result if new result does not vary enough.

    A None result is passed through and resets the held value, so the first
    result after it is returned as is.

    The held value is kept in the returned wrapper: create one per entity,
    not at module level or in a shared entity description.
    """
    last_value: Any = None

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        nonlocal last_value

        value = func(*args, **kwargs)

        if value is None:
            last_value = None
            return value

        if last_value is not None and abs(value - last_value) < ignored_variance:
            return last_value

        last_value = value
        return value

    return wrapper
