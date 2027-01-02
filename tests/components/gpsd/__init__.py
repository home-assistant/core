"""Tests for the GPSD integration."""

import asyncio
from typing import Self

from gps.aiogps import aiogps
from gps.client import dictwrapper


class FakeGPSDClient(aiogps):
    """Fake GPSD client that yields messages from a queue."""

    def __init__(self, *args, **kwargs) -> None:
        """Initialize the fake client."""
        super().__init__(*args, **kwargs)
        self.queue: asyncio.Queue[str | Exception] = asyncio.Queue()
        self.exited = False

    async def __aenter__(self) -> Self:
        """Enter the async context manager."""
        return self

    async def __aexit__(self, *_args: object) -> None:
        """Exit the async context manager."""
        self.exited = True

    def __aiter__(self) -> Self:
        """Return the async iterator."""
        return self

    async def __anext__(self) -> dictwrapper:
        """Return the next message."""
        response = await self.queue.get()
        if isinstance(response, Exception):
            raise response
        self.unpack(response)
        self._oldstyle_shim()
        return self.data
