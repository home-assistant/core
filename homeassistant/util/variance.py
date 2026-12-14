"""Util functions to help filter out similar results."""

from collections.abc import Callable
from datetime import datetime, timedelta
import functools
from typing import Any, overload


@overload
def ignore_variance[**_P](
    func: Callable[_P, int], ignored_variance: int
) -> Callable[_P, int]: ...


@overload
def ignore_variance[**_P](
    func: Callable[_P, float], ignored_variance: float
) -> Callable[_P, float]: ...


@overload
def ignore_variance[**_P](
    func: Callable[_P, datetime], ignored_variance: timedelta
) -> Callable[_P, datetime]: ...


@overload
def ignore_variance[**_P](
    func: Callable[_P, int | None], ignored_variance: int
) -> Callable[_P, int | None]: ...


@overload
def ignore_variance[**_P](
    func: Callable[_P, float | None], ignored_variance: float
) -> Callable[_P, float | None]: ...


@overload
def ignore_variance[**_P](
    func: Callable[_P, datetime | None], ignored_variance: timedelta
) -> Callable[_P, datetime | None]: ...


def ignore_variance[**_P, _R: (int, float, datetime)](
    func: Callable[_P, _R | None], ignored_variance: Any
) -> Callable[_P, _R | None]:
    """Wrap a function that returns old result if new result does not vary enough.

    A None result is passed through and resets the held value, so the first
    result after it is returned as is.

    The held value is kept in the returned wrapper: create one per entity,
    not at module level or in a shared entity description.
    """
    last_value: _R | None = None

    @functools.wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R | None:
        nonlocal last_value

        value = func(*args, **kwargs)

        if value is None:
            last_value = None
            return None

        if last_value is not None and abs(value - last_value) < ignored_variance:
            return last_value

        last_value = value
        return value

    return wrapper
