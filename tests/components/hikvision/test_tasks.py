"""Tests for running Hikvision work to its end through cancellations."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
import threading
from typing import Any
from unittest.mock import MagicMock, patch

from pyhik.isapi import ISAPIAuthError
import pytest

from homeassistant.components.hikvision.tasks import async_complete, async_run_to_end
from homeassistant.core import HomeAssistant


async def _fail() -> None:
    """End with an error."""
    raise RuntimeError("failed")


async def _succeed() -> None:
    """End without one."""


@pytest.mark.parametrize(
    ("outcome", "logged"),
    [pytest.param(_fail, True, id="fails"), pytest.param(_succeed, False, id="works")],
)
async def test_work_finished_for_a_cancelled_caller_logs_only_its_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    outcome: Callable[[], Awaitable[None]],
    logged: bool,
) -> None:
    """Test what runs to its end for a cancelled caller reports an error it hits.

    Nothing else would: the caller only sees the cancellation.
    """
    release = asyncio.Event()

    async def _work() -> None:
        await release.wait()
        await outcome()

    task = hass.async_create_task(async_complete(_work()))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert ("Error while dealing with a cancelled request" in caplog.text) is logged


async def test_an_error_while_dealing_with_a_cancelled_job_is_logged(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the handler of a cancelled job's error cannot hide the cancellation."""
    started = threading.Event()
    finish = threading.Event()

    def _job() -> None:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    async def _broken_handler(err: BaseException) -> None:
        raise RuntimeError("handler failed")

    task = hass.async_create_task(
        async_run_to_end(hass, _job, on_error=_broken_handler)
    )
    await hass.async_add_executor_job(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert "Error while dealing with a cancelled request" in caplog.text


@pytest.fixture
def queued_jobs(
    hass: HomeAssistant,
) -> Generator[list[tuple[asyncio.Future[Any], Callable[[], None]]]]:
    """Queue the executor jobs without running them: the test starts each worker."""
    queued: list[tuple[asyncio.Future[Any], Callable[[], None]]] = []

    def _not_run_yet(target: Callable[[], None]) -> asyncio.Future[Any]:
        future: asyncio.Future[Any] = hass.loop.create_future()
        queued.append((future, target))
        return future

    with patch.object(hass, "async_add_executor_job", _not_run_yet):
        yield queued


async def _start_the_worker(run: asyncio.Task[Any], target: Callable[[], None]) -> None:
    """Run the queued job in its worker, as a thread picking it up does."""
    target()


async def _end_the_caller(run: asyncio.Task[Any], target: Callable[[], None]) -> None:
    """Let the cancelled caller end."""
    with pytest.raises(asyncio.CancelledError):
        await run


@pytest.mark.parametrize(
    "order",
    [
        pytest.param(
            (_end_the_caller, _start_the_worker),
            id="worker_starts_after_the_caller_ends",
        ),
        # Future.cancel() marks the future at once, but the queued job only hears
        # of it on a later turn of the loop: a worker can start in between.
        pytest.param(
            (_start_the_worker, _end_the_caller),
            id="worker_starts_before_the_loop_runs_again",
        ),
    ],
)
async def test_a_job_cancelled_before_it_starts_is_not_run(
    hass: HomeAssistant,
    queued_jobs: list[tuple[asyncio.Future[Any], Callable[[], None]]],
    order: tuple[
        Callable[[asyncio.Task[Any], Callable[[], None]], Awaitable[None]], ...
    ],
) -> None:
    """Test a job whose executor future is cancelled before it starts never runs.

    Whenever its worker picks it up after the cancellation.
    """
    job = MagicMock()
    run = hass.async_create_task(async_run_to_end(hass, job))
    await asyncio.sleep(0)
    future, target = queued_jobs[0]
    future.cancel()

    for step in order:
        await step(run, target)

    job.assert_not_called()
