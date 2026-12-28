"""Run Hikvision work to its end through the cancellation of its callers."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
import contextlib
from functools import partial
import logging
import threading
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util.async_ import create_eager_task

_LOGGER = logging.getLogger(__name__)


async def _async_wait_to_end(awaitable: asyncio.Future[Any]) -> None:
    """Wait for a future to end, through any cancellation of the caller."""
    while not awaitable.done():
        try:
            # Not the future itself: awaiting it would cancel it with the caller.
            await asyncio.wait((awaitable,))
        except asyncio.CancelledError:
            # Cancelled again: it is still running, so keep waiting.
            continue


async def async_complete[_T](
    awaitable: Coroutine[Any, Any, _T] | asyncio.Future[_T],
) -> _T:
    """Run something to its end even if the caller is cancelled meanwhile.

    The cancellation is passed on once it has ended: what deals with a rejected
    password must not stop halfway, with the stream stopped but no new credentials
    asked for.
    """
    if isinstance(awaitable, asyncio.Future):
        # Shared with others: each of them waits for the same one.
        task = awaitable
    else:
        # Started at once: it often ends without waiting, like a plain await would.
        task = create_eager_task(awaitable)
    try:
        if not task.done():
            await asyncio.wait((task,))
    except asyncio.CancelledError:
        await _async_wait_to_end(task)
        if not task.cancelled() and task.exception() is not None:
            _LOGGER.error(
                "Error while dealing with a cancelled request",
                exc_info=task.exception(),
            )
        raise
    return task.result()


def _async_add_tracked_job[_T](
    hass: HomeAssistant, job: Callable[..., _T], *args: Any
) -> asyncio.Future[_T]:
    """Run a job in the executor, and return a future that only the job ends.

    The future of the executor can be cancelled by others, Home Assistant cancels
    them when it stops, while the job keeps running in its thread: the client must
    not be released, or closed, under it. This one is done when the job is, with
    its result or error, or cancelled if the job never started.
    """
    loop = asyncio.get_running_loop()
    ended: asyncio.Future[_T] = loop.create_future()
    state = threading.Lock()
    started = False
    abandoned = False
    # Set once the executor future is known: the worker can start before
    # async_add_executor_job has even returned.
    registered = threading.Event()
    executor_future: asyncio.Future[None] | None = None

    def _end(outcome: Callable[[], object]) -> None:
        if not ended.done():
            outcome()

    def _report(outcome: Callable[[], object]) -> None:
        # A closed loop raises: nothing waits any more.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_end, outcome)

    def _run() -> None:
        nonlocal started, abandoned
        registered.wait()
        with state:
            # Cancelled while queued, even if _executor_done has not run yet.
            if abandoned or (
                executor_future is not None and executor_future.cancelled()
            ):
                abandoned = True
                return
            started = True
        try:
            result = job(*args)
        except BaseException as err:  # noqa: BLE001
            _report(partial(ended.set_exception, err))
        else:
            _report(partial(ended.set_result, result))

    def _executor_done(future: asyncio.Future[None]) -> None:
        nonlocal abandoned
        if not future.cancelled():
            return
        with state:
            if started:
                # Running anyway: it reports when it ends.
                return
            abandoned = True
        _end(ended.cancel)

    try:
        executor_future = hass.async_add_executor_job(_run)
    finally:
        registered.set()
    executor_future.add_done_callback(_executor_done)
    return ended


async def _async_await(awaitable: Awaitable[None]) -> None:
    """Wait for an awaitable, as a coroutine a task can run."""
    await awaitable


async def async_run_to_end[_T](
    hass: HomeAssistant,
    job: Callable[..., _T],
    *args: Any,
    on_error: Callable[[BaseException], Awaitable[None]] | None = None,
    on_result: Callable[[_T], Awaitable[None]] | None = None,
) -> _T:
    """Run a job in the executor, and wait for it to end even if cancelled.

    An executor job cannot be stopped: a caller that is cancelled while it runs
    must not release the lock of the client, or close the client, under it. The
    cancellation is passed on once the job has ended.

    The caller does not see what the job did once it is cancelled, so ``on_error``
    is given what it raised, or ``on_result`` what it returned, first, and is run
    to its end as well: a rejected password must still be dealt with, and a change
    the device made must still be shown.
    """
    future = _async_add_tracked_job(hass, job, *args)
    try:
        if not future.done():
            # Not the future itself: awaiting it would cancel it with the caller.
            await asyncio.wait((future,))
    except asyncio.CancelledError:
        await _async_wait_to_end(future)
        handling: Awaitable[None] | None = None
        if future.cancelled():
            pass
        elif (err := future.exception()) is not None:
            if on_error is not None:
                handling = on_error(err)
        elif on_result is not None:
            handling = on_result(future.result())
        if handling is not None:
            # Started at once: a rejection is recorded before anything else runs,
            # such as a snapshot that would send the password again.
            handler = create_eager_task(_async_await(handling))
            await _async_wait_to_end(handler)
            if not handler.cancelled() and handler.exception() is not None:
                _LOGGER.error(
                    "Error while dealing with a cancelled request",
                    exc_info=handler.exception(),
                )
        raise
    return future.result()
