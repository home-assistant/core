"""Tests for the alert component."""

import asyncio


async def async_settle() -> None:
    """Run pending callbacks, async_block_till_done waits for automations to end."""
    for _ in range(50):
        await asyncio.sleep(0)
