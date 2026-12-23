"""Decorators for the Marketplace."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any


def concurrent[**P, T](
    concurrenttasks: int,
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Coroutine[Any, Any, T]]]:
    """Limit how many calls of the decorated function run at the same time."""

    max_concurrent = asyncio.Semaphore(concurrenttasks)

    def inner_function(
        function: Callable[P, Awaitable[T]],
    ) -> Callable[P, Coroutine[Any, Any, T]]:
        @wraps(function)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            async with max_concurrent:
                return await function(*args, **kwargs)

        return wrapper

    return inner_function
