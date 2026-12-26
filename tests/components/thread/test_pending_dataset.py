"""Test the pending dataset bookkeeping shared by border router integrations."""

import asyncio

import pytest

from homeassistant.components.thread import (
    async_dataset_change_lock,
    async_get_dataset_lock,
    async_run_dataset_change,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.core import CoreState, HassJob, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component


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


async def test_a_change_failing_once_its_caller_is_cancelled_is_logged(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure nobody waits for any more is logged."""
    writing = asyncio.Event()
    release = asyncio.Event()

    async def change() -> None:
        async with async_dataset_change_lock(hass):
            writing.set()
            await release.wait()
            raise HomeAssistantError("write failed")

    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await writing.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    await hass.async_block_till_done()

    assert "Thread dataset change failed" in caplog.text
    assert "write failed" in caplog.text


async def test_stopping_waits_for_a_change_under_way(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Stopping waits for a change holding the lock to finish, and no longer."""
    writing = asyncio.Event()
    release = asyncio.Event()

    async def change() -> None:
        async with async_dataset_change_lock(hass):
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
    assert "Timed out waiting for shutdown jobs" not in caplog.text


async def test_a_change_asked_for_while_stopping_is_refused(
    hass: HomeAssistant,
) -> None:
    """Once shutdown jobs run, a new change would be waited for by none of them."""
    assert await async_setup_component(hass, DOMAIN, {})
    started = False
    refused: HomeAssistantError | None = None

    async def change() -> None:
        nonlocal started
        started = True

    async def ask_while_stopping() -> None:
        nonlocal refused
        try:
            await async_run_dataset_change(hass, change)
        except HomeAssistantError as err:
            refused = err

    hass.async_add_shutdown_job(HassJob(ask_while_stopping))
    await hass.async_stop(force=True)

    assert refused is not None
    assert refused.translation_key == "stopping"
    assert not started


async def test_a_change_waiting_for_the_lock_is_refused_once_stopping(
    hass: HomeAssistant,
) -> None:
    """Stopping does not wait for a change queued on the lock, which is then refused.

    The lock is held by router setup or a config flow, which no shutdown job
    waits for.
    """
    started = False

    async def change() -> None:
        nonlocal started
        async with async_dataset_change_lock(hass):
            started = True

    lock = async_get_dataset_lock(hass)
    await lock.acquire()
    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await asyncio.sleep(0)
    stop = asyncio.create_task(hass.async_stop(force=True))
    for _ in range(20):
        if hass.state is not CoreState.running:
            break
        await asyncio.sleep(0)
    # The shutdown jobs are through while the lock is held.
    assert hass.state is CoreState.stopping
    lock.release()
    await stop

    with pytest.raises(HomeAssistantError) as exc_info:
        await caller
    assert exc_info.value.translation_key == "stopping"
    assert not started
