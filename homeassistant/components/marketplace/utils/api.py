"""Calls of the API client."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def async_call_api[T](
    method: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any
) -> T:
    """Call a method of the API client, and stay cancelled when the request was.

    The API client turns the cancellation of a request into an error of its own.
    Taken for a refusal, an unload would wait for all that follows.
    """
    try:
        return await method(*args, **kwargs)
    except Exception as exception:
        # Raised while it handled the cancellation, any other error is what it says
        if isinstance(exception.__context__, asyncio.CancelledError):
            raise asyncio.CancelledError from None
        raise
