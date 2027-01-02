"""The QueueManager class."""

import asyncio
from collections.abc import Coroutine
import inspect
import time
from typing import Any

from ..exceptions import ExecutionInProgressError
from .logger import LOGGER


class QueueManager:
    """The QueueManager class."""

    def __init__(self) -> None:
        """Initialize the queue manager."""
        self.queue: list[Coroutine[Any, Any, Any]] = []
        self.running = False
        self._runs: list[asyncio.Task[Any]] = []

    @property
    def pending_tasks(self) -> int:
        """Return a count of pending tasks in the queue."""
        return len(self.queue)

    @property
    def has_pending_tasks(self) -> bool:
        """Return if tasks wait in the queue."""
        return self.pending_tasks != 0

    def clear(self) -> None:
        """Clear the queue, the tasks that did not start never will."""
        for task in self.queue:
            if inspect.getcoroutinestate(task) == inspect.CORO_CREATED:
                task.close()
        self.queue = []

    async def async_stop(self) -> None:
        """Stop the tasks that run, and clear the ones that did not start."""
        runs = self._runs
        running = [run.get_coro() for run in runs]
        # The execution takes nothing more once these ended. What runs is
        # cancelled, not closed: a task of it may not have had its first step
        self.queue = [task for task in self.queue if task not in running]
        self.clear()
        for run in runs:
            run.cancel()
        await asyncio.gather(*runs, return_exceptions=True)

    def add(self, task: Coroutine[Any, Any, Any]) -> None:
        """Add a task to the queue."""
        self.queue.append(task)

    async def execute(self, number_of_tasks: int | None = None) -> None:
        """Execute the tasks in the queue."""
        if self.running:
            LOGGER.debug("<QueueManager> Execution is already running")
            raise ExecutionInProgressError
        if len(self.queue) == 0:
            LOGGER.debug("<QueueManager> The queue is empty")
            return

        self.running = True
        try:
            await self._async_execute(number_of_tasks)
        finally:
            self.running = False

    async def _async_execute(self, number_of_tasks: int | None) -> None:
        """Execute a number of the tasks in the queue."""
        LOGGER.debug("<QueueManager> Checking out tasks to execute")
        local_queue = list(
            self.queue[:number_of_tasks] if number_of_tasks else self.queue
        )

        LOGGER.debug(
            "<QueueManager> Starting queue execution for %s tasks", len(local_queue)
        )
        start = time.time()
        self._runs = [asyncio.create_task(task) for task in local_queue]
        try:
            result = await asyncio.gather(*self._runs, return_exceptions=True)
        finally:
            self._runs = []
        for entry in result:
            if isinstance(entry, Exception):
                LOGGER.error("<QueueManager> %s", entry)
        end = time.time() - start

        # A clear while they ran already emptied the queue
        for task in local_queue:
            if task in self.queue:
                self.queue.remove(task)

        LOGGER.debug(
            "<QueueManager> Queue execution finished for %s tasks finished in %.2f seconds",
            len(local_queue),
            end,
        )
        if self.has_pending_tasks:
            LOGGER.debug(
                "<QueueManager> %s tasks remaining in the queue", len(self.queue)
            )
