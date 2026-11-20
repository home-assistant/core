"""Bookkeeping for pending datasets written to Thread border routers.

Shared by the integrations that write them: a pending dataset sent through one
border router propagates over its whole network, so a write through another
router, or another integration's, must wait until it has.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine
from contextlib import asynccontextmanager
import math
import time
from typing import Any
from uuid import uuid4

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

DATASET_LOCK_KEY: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_dataset_lock")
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
        """Return the seconds a network's window has left, zero when none is open.

        Devices being moved onto the network hold it open too.
        """
        key = extended_pan_id.lower()
        held = f"{_HELD}{key}:"
        return max(
            (
                _seconds_left(window)
                for name, window in self._windows.items()
                if name == key or name.startswith(held)
            ),
            default=0,
        )

    def pending_seconds_left(self, extended_pan_id: str) -> int:
        """Return the seconds a pending dataset written to a network propagates."""
        return _seconds_left(self._windows.get(extended_pan_id.lower()))

    def held_networks(self) -> set[str]:
        """Return the networks devices being moved hold."""
        return {
            name.split(":")[1]
            for name, window in self._windows.items()
            if name.startswith(_HELD) and _seconds_left(window)
        }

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
        is given up after write_timeout, its save included; then set to the
        delay from the router's answer. A failed write keeps the window from
        then on when in_flight says it may still propagate, and hands it back
        otherwise; a write given up may still land. Either way the leader may
        take it a while later.
        """
        keys = _keys(extended_pan_ids)
        previous = {key: self._windows.get(key) for key in keys}

        try:
            async with asyncio.timeout(write_timeout):
                await self._async_set(
                    _from_now(keys, delay + write_timeout + LATE_TAKE_S)
                )
                await write()
        except TimeoutError:
            await self._async_set(_from_now(keys, delay + LATE_TAKE_S))
            # Not chained: the timeout is no sign that nothing was sent.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_write_timed_out",
            ) from None
        except HomeAssistantError as err:
            if await in_flight(err):
                await self._async_set(_from_now(keys, delay + LATE_TAKE_S))
            else:
                await self._async_set(previous)
            raise
        # Counted from the router's answer, not from the request.
        await self._async_set(_from_now(keys, delay))

    @asynccontextmanager
    async def async_hold(
        self, extended_pan_ids: Collection[str], seconds: float
    ) -> AsyncIterator[NetworkHold]:
        """Keep the networks' windows open while devices are moved between them.

        Opened for seconds, the longest the move can take, so that a restart
        meanwhile keeps it. Each move holds the networks on its own, so moves
        run side by side; handed back when the move ends, unless the hold is
        kept past it.
        """
        hold = NetworkHold(
            self._async_set,
            {f"{_HELD}{key}:{uuid4().hex}" for key in _keys(extended_pan_ids)},
        )
        try:
            await hold.async_extend(seconds)
            yield hold
        finally:
            await self._async_set(dict.fromkeys(hold.keys, hold.kept))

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


class NetworkHold:
    """Networks held while devices are moved between them."""

    def __init__(
        self,
        set_windows: Callable[[dict[str, _Window | None]], Awaitable[None]],
        keys: set[str],
    ) -> None:
        """Initialize for the records of the hold."""
        self._set_windows = set_windows
        self.keys = keys
        self.kept: _Window | None = None

    async def async_extend(self, seconds: float) -> None:
        """Hold the networks for seconds from now, on disk too."""
        await self._set_windows(_from_now(self.keys, seconds))

    def keep_for(self, seconds: float) -> None:
        """Keep the networks held for seconds from now, past the move's end.

        Zero hands them back when the move ends.
        """
        self.kept = (time.monotonic() + seconds, seconds) if seconds > 0 else None


# Prefixes the records of devices being moved onto a network.
_HELD = "held:"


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


async def async_run_dataset_change[_R](
    hass: HomeAssistant, change: Callable[[], Coroutine[Any, Any, _R]]
) -> _R:
    """Run a dataset change to its end, whatever becomes of its caller.

    In a task of its own, which callers such as websocket commands await
    shielded, so cancelling them leaves it running. Stopping Home Assistant
    waits for it at most for its shutdown stage, 20 s; a change cut off then
    is covered by the window saved before its write. The change takes the
    dataset lock itself.
    """
    task = hass.async_create_task(change(), "thread dataset change", eager_start=True)
    if not task.done():

        async def finish() -> None:
            await asyncio.wait([task])

        # Running tasks are only cancelled once Home Assistant stops, never
        # waited for.
        remove = hass.async_add_shutdown_job(HassJob(finish))
        task.add_done_callback(lambda _: remove())
    return await asyncio.shield(task)
