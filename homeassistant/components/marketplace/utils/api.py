"""Calls of the API client."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def async_call_api[T](
    method: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any
) -> T:
    """Call a method of the API client, and stay cancelled when that is asked for.

    The API client turns the cancellation of a request into an error of its own.
    Taken for a refusal, an unload would wait for all that follows.
    """
    try:
        return await method(*args, **kwargs)
    except Exception:
        if (task := asyncio.current_task()) and task.cancelling():
            raise asyncio.CancelledError from None
        raise
