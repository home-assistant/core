"""Test the pending dataset bookkeeping shared by border router integrations."""

import asyncio

import pytest

from homeassistant.components.thread import (
    async_get_dataset_lock,
    async_run_dataset_change,
)
from homeassistant.core import CoreState, HomeAssistant

XPAN_A = "f642646da209b1c0"
XPAN_B = "1111111122222222"


async def test_dataset_lock_is_shared(hass: HomeAssistant) -> None:
    """Every caller gets the same lock."""
    assert async_get_dataset_lock(hass) is async_get_dataset_lock(hass)


async def test_a_change_under_way_finishes_when_its_caller_is_cancelled(
    hass: HomeAssistant,
) -> None:
    """Cancelling the caller lets a change under way finish, holding the lock."""
    writing = asyncio.Event()
    release = asyncio.Event()
    done = False

    async def change() -> None:
        nonlocal done
        async with async_get_dataset_lock(hass):
            writing.set()
            await release.wait()
            done = True

    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await writing.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    # The change keeps the lock until it is through.
    assert async_get_dataset_lock(hass).locked()
    release.set()
    # Taken once the change is done.
    async with async_get_dataset_lock(hass):
        pass
    assert done


async def test_stopping_waits_for_a_change_under_way(hass: HomeAssistant) -> None:
    """Stopping waits for a change under way to finish."""
    writing = asyncio.Event()
    release = asyncio.Event()

    async def change() -> None:
        writing.set()
        await release.wait()

    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await writing.wait()
    stop = asyncio.create_task(hass.async_stop(force=True))
    for _ in range(20):
        await asyncio.sleep(0)
    # Nothing is stopped before the change is through.
    assert hass.state is CoreState.running
    release.set()
    await stop
    await caller
