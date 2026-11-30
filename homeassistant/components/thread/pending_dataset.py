"""Bookkeeping for pending datasets written to Thread border routers.

Shared by the integrations that write them: a pending dataset sent through one
border router propagates over its whole network, so a write through another
router, or another integration's, must wait until it has.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine
from contextlib import asynccontextmanager
import logging
import math
import time
from typing import Any

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DATASET_LOCK_KEY: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_dataset_lock")
DATASET_CHANGES_KEY: HassKey[_DatasetChanges] = HassKey(f"{DOMAIN}_dataset_changes")
PROPAGATION_WINDOWS_KEY: HassKey[PropagationWindows] = HassKey(
    f"{DOMAIN}_propagation_windows"
)
PROPAGATION_WINDOWS_STORAGE_KEY = f"{DOMAIN}.propagation_windows"
PROPAGATION_WINDOWS_STORAGE_VERSION = 1

# A leader can take a write its router gave up on: OTBR answers after 30 s,
# CoAP retransmits for up to 45 s (RFC 7252 section 4.8.2).
LATE_TAKE_S = 20

# A window's deadline on the monotonic clock, which setting the clock does not
# move, and its length, which caps what is left of one loaded from disk.
type _Window = tuple[float, float]


def _seconds_left(window: _Window | None) -> int:
    """Return the whole seconds a window has left, zero once it has passed."""
    if window is None:
        return 0
    return max(0, math.ceil(window[0] - time.monotonic()))


class PropagationWindows:
    """Per network, until when a pending dataset sent from here propagates.

    Kept on disk and across routers: one that has not learned a pending
    dataset yet would accept a second one superseding it.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the record."""
        self._store = Store[dict[str, list[float]]](
            hass,
            PROPAGATION_WINDOWS_STORAGE_VERSION,
            PROPAGATION_WINDOWS_STORAGE_KEY,
            # A restart mid-write must not truncate the record.
            atomic_writes=True,
        )
        self._windows: dict[str, _Window] = {}

    async def async_load(self) -> None:
        """Load the recorded windows, saved with their deadline on the wall clock."""
        if data := await self._store.async_load():
            now = dt_util.utcnow().timestamp()
            self._windows = {
                key: (time.monotonic() + min(until - now, length), length)
                for key, (until, length) in data.items()
            }

    def seconds_left(self, extended_pan_id: str) -> int:
        """Return the seconds a network's window has left, zero when none is open."""
        return _seconds_left(self._windows.get(extended_pan_id.lower()))

    async def async_write(
        self,
        extended_pan_ids: Collection[str],
        delay: float,
        write: Callable[[], Awaitable[None]],
        *,
        write_timeout: float,
        in_flight: Callable[[HomeAssistantError], Awaitable[bool]],
    ) -> None:
        """Run a pending dataset write inside the window it opens on the networks.

        Opened before the write, wide enough to cover the write itself, which
        is given up after write_timeout, its save included, and a leader
        taking it late; then set to the delay from the router's answer. A
        write given up, or one that failed when in_flight says it may still
        propagate, keeps the window opened before it; any other failure, a
        failed save before the write included, hands it back.
        """
        keys = _keys(extended_pan_ids)
        previous = {key: self._windows.get(key) for key in keys}
        started = False

        try:
            async with asyncio.timeout(write_timeout):
                await self._async_set(
                    _from_now(keys, delay + write_timeout + LATE_TAKE_S)
                )
                started = True
                await write()
        except TimeoutError:
            # Not chained: the timeout is no sign that nothing was sent.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_write_timed_out",
            ) from None
        except HomeAssistantError as err:
            # Nothing was sent if the window was not saved.
            if not started or not await in_flight(err):
                await self._async_set(previous)
            raise
        # Counted from the router's answer, not from the request.
        await self._async_set(_from_now(keys, delay))

    async def _async_set(self, windows: dict[str, _Window | None]) -> None:
        for key, window in windows.items():
            if window is None:
                self._windows.pop(key, None)
            else:
                self._windows[key] = window
        for key in [
            key for key, window in self._windows.items() if not _seconds_left(window)
        ]:
            del self._windows[key]
        # On disk, the deadline is on the wall clock. A save cut off would land
        # after the next one and undo it.
        offset = dt_util.utcnow().timestamp() - time.monotonic()
        await asyncio.shield(
            self._store.async_save(
                {
                    key: [deadline + offset, length]
                    for key, (deadline, length) in self._windows.items()
                }
            )
        )


def _keys(extended_pan_ids: Collection[str]) -> set[str]:
    return {extended_pan_id.lower() for extended_pan_id in extended_pan_ids}


def _from_now(keys: set[str], seconds: float) -> dict[str, _Window | None]:
    return dict.fromkeys(keys, (time.monotonic() + seconds, seconds))


@singleton(PROPAGATION_WINDOWS_KEY, async_=True)
async def async_get_propagation_windows(hass: HomeAssistant) -> PropagationWindows:
    """Return the propagation windows, loading them on first use."""
    windows = PropagationWindows(hass)
    await windows.async_load()
    return windows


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
    for the lock holds nothing up; one cut off by stopping is covered by the
    window saved before its write.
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
