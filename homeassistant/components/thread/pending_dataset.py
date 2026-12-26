"""Serialisation of pending dataset writes to Thread border routers.

Shared by the integrations that write them: a write through one border router,
or another integration's, waits for the one under way.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
import logging
from typing import Any

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DATASET_LOCK_KEY: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_dataset_lock")
DATASET_CHANGES_KEY: HassKey[_DatasetChanges] = HassKey(f"{DOMAIN}_dataset_changes")


@callback
def async_get_dataset_lock(hass: HomeAssistant) -> asyncio.Lock:
    """Return the lock serializing dataset writes across all border routers.

    Callers hold it across their read and write.
    """
    if (lock := hass.data.get(DATASET_LOCK_KEY)) is None:
        lock = hass.data[DATASET_LOCK_KEY] = asyncio.Lock()
    return lock


class DatasetChangeRefused(HomeAssistantError):
    """A dataset change refused before it wrote to a router.

    Not logged once its caller is gone, unlike a failure.
    """


class _Stopping(DatasetChangeRefused):
    """A dataset change refused because Home Assistant is stopping."""

    def __init__(self) -> None:
        super().__init__(translation_domain=DOMAIN, translation_key="stopping")


class _DatasetChanges:
    """The change holding the dataset lock, which stopping Home Assistant waits for."""

    def __init__(self) -> None:
        self.released: asyncio.Event | None = None
        self.stopping = False

    async def async_drain(self) -> None:
        # A change getting the lock from here would be waited for by no shutdown job.
        self.stopping = True
        if self.released is not None:
            await self.released.wait()


@callback
def async_setup_dataset_changes(hass: HomeAssistant) -> None:
    """Have stopping Home Assistant wait for the dataset change under way.

    Called as thread sets up: stopping runs only the shutdown jobs registered
    before it starts.
    """
    _dataset_changes(hass)


@callback
def _dataset_changes(hass: HomeAssistant) -> _DatasetChanges:
    if (changes := hass.data.get(DATASET_CHANGES_KEY)) is None:
        changes = hass.data[DATASET_CHANGES_KEY] = _DatasetChanges()
        hass.async_add_shutdown_job(HassJob(changes.async_drain))
    return changes


async def async_run_dataset_change[_R](
    hass: HomeAssistant, change: Callable[[], Coroutine[Any, Any, _R]]
) -> _R:
    """Run a dataset change to its end, whatever becomes of its caller.

    In a task of its own, so cancelling callers such as websocket commands
    leaves it running; then a failure it raises is logged, a
    DatasetChangeRefused not. The change takes the dataset lock itself, with
    async_dataset_change_lock. Stopping Home Assistant refuses one asked for
    from then on.
    """
    if _dataset_changes(hass).stopping:
        raise _Stopping
    task = hass.async_create_task(change(), "thread dataset change", eager_start=True)
    try:
        # Not asyncio.shield, which logs any exception once its caller is gone.
        await asyncio.wait((task,))
    except asyncio.CancelledError:
        task.add_done_callback(_log_failure)
        raise
    return task.result()


def _log_failure(task: asyncio.Task[Any]) -> None:
    if task.cancelled() or isinstance(
        err := task.exception(), DatasetChangeRefused | None
    ):
        return
    _LOGGER.error("Thread dataset change failed", exc_info=err)


@callback
def async_check_not_stopping(hass: HomeAssistant) -> None:
    """Refuse a change that has not written to its router once stopping began.

    Stopping Home Assistant waits for it only for its shutdown stage, 20 s: a
    write started late may be cut off half done.
    """
    if _dataset_changes(hass).stopping:
        raise _Stopping


@asynccontextmanager
async def async_dataset_change_lock(hass: HomeAssistant) -> AsyncIterator[None]:
    """Take the dataset lock for a change run with async_run_dataset_change.

    Stopping Home Assistant waits for a change holding it at most for its
    shutdown stage, 20 s, and refuses one getting it from then on: that change
    would start on its router with little of the stage left. One still waiting
    for the lock holds nothing up.
    """
    changes = _dataset_changes(hass)
    async with async_get_dataset_lock(hass):
        async_check_not_stopping(hass)
        changes.released = released = asyncio.Event()
        try:
            yield
        finally:
            changes.released = None
            released.set()
