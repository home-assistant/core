"""Bookkeeping for pending datasets written to Thread border routers.

Shared by the integrations that write them: a pending dataset sent through one
border router propagates over its whole network, so a write through another
router, or another integration's, must wait until it has.
"""

import asyncio
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Hashable,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
import math
import time
from typing import Any
from uuid import uuid4

from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .dataset_store import DatasetStore

_LOGGER = logging.getLogger(__name__)

# A border router that cannot be read back is tried this often, this far apart,
# then on this far apart while its change awaits confirmation.
READ_BACK_TRIES = 5
READ_BACK_RETRY_S = 60
READ_BACK_SLOW_RETRY_S = 15 * 60

DATASET_LOCK_KEY: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_dataset_lock")
DATASET_CHANGES_KEY: HassKey[_DatasetChanges] = HassKey(f"{DOMAIN}_dataset_changes")
PROPAGATION_WINDOWS_KEY: HassKey[PropagationWindows] = HassKey(
    f"{DOMAIN}_propagation_windows"
)
PROPAGATION_WINDOWS_STORAGE_KEY = f"{DOMAIN}.propagation_windows"
PROPAGATION_WINDOWS_STORAGE_VERSION = 1
UNCONFIRMED_CHANGES_KEY: HassKey[UnconfirmedChanges] = HassKey(
    f"{DOMAIN}_unconfirmed_changes"
)
UNCONFIRMED_CHANGES_STORAGE_KEY = f"{DOMAIN}.unconfirmed_changes"
UNCONFIRMED_CHANGES_STORAGE_VERSION = 1

# A change none of whose border routers could be read back for this long is
# left to the user: its network is not held off any longer.
UNCONFIRMED_MAX_S = 24 * 60 * 60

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

    def open_windows(self) -> dict[str, int]:
        """Return the seconds each pending dataset's window has left, by network."""
        return {
            key: left
            for key, window in self._windows.items()
            if not key.startswith(_HELD) and (left := _seconds_left(window))
        }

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


@dataclass(frozen=True, slots=True)
class UnconfirmedChange:
    """A change of a network written from here, awaiting confirmation."""

    # Confirmed once the store holds a dataset of the network at least this new.
    until: tuple[int, int]
    # Identifies the change, so that a read-back drops no other.
    generation: str
    # When it was written on the wall clock, kept on disk for a restart, and
    # its deadline on the monotonic clock, which setting the clock does not move.
    written: float
    deadline: float
    # For a network merged into another: held while that one's change is.
    follows: str | None = None
    # The router written through, by integration and key: it may run the
    # change while it is not listed.
    writer: tuple[str, Hashable] | None = None


def after(timestamp: tuple[int, int]) -> tuple[int, int]:
    """Return the least active timestamp newer than timestamp."""
    return (timestamp[0], timestamp[1] + 1)


class UnconfirmedChanges:
    """Per network, a change written from here that the dataset store has not followed.

    Until the store holds a dataset at least as new as the change, however it
    learns of it, the stored dataset may be one the network has left, so no
    border router or device joins the network with it. Recorded before the
    change is sent and kept on disk; done with once the store passes it, the
    change turns out not to have landed, or UNCONFIRMED_MAX_S has passed.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the record."""
        self._store = Store[dict[str, dict[str, Any]]](
            hass,
            UNCONFIRMED_CHANGES_STORAGE_VERSION,
            UNCONFIRMED_CHANGES_STORAGE_KEY,
            atomic_writes=True,
        )
        self._changes: dict[str, UnconfirmedChange] = {}

    async def async_load(self) -> None:
        """Load the recorded changes; what is left of one is capped at UNCONFIRMED_MAX_S."""
        if not (data := await self._store.async_load()):
            return
        now = dt_util.utcnow().timestamp()
        for key, saved in data.items():
            try:
                until = (int(saved["until"][0]), int(saved["until"][1]))
                written = float(saved["written"])
                generation = str(saved["generation"])
                follows = (
                    None if saved.get("follows") is None else str(saved["follows"])
                )
                writer = (
                    None
                    if (saved_writer := saved.get("writer")) is None
                    else (str(saved_writer[0]), _hashable(saved_writer[1]))
                )
            except KeyError, IndexError, TypeError, ValueError:
                continue
            left = min(UNCONFIRMED_MAX_S - (now - written), UNCONFIRMED_MAX_S)
            self._changes[key] = UnconfirmedChange(
                until, generation, written, time.monotonic() + left, follows, writer
            )

    @callback
    def is_unconfirmed(self, extended_pan_id: str, store: DatasetStore) -> bool:
        """Return whether a change of the network awaits confirmation."""
        change = self._changes.get(extended_pan_id.lower())
        if change is None or time.monotonic() > change.deadline:
            return False
        if change.follows is not None:
            target = self._changes.get(change.follows)
            return (
                target is not None
                and target.generation == change.generation
                and self.is_unconfirmed(change.follows, store)
            )
        newest = store.async_newest_timestamp(extended_pan_id)
        return newest is None or newest < change.until

    @callback
    def get(self, extended_pan_id: str) -> UnconfirmedChange | None:
        """Return the change recorded for a network, if any."""
        return self._changes.get(extended_pan_id.lower())

    @callback
    def merged(self, extended_pan_id: str, generation: str) -> list[str]:
        """Return the networks the network's change of generation merged into it."""
        key = extended_pan_id.lower()
        return [
            source
            for source, change in self._changes.items()
            if change.follows == key and change.generation == generation
        ]

    @callback
    def networks(self, store: DatasetStore) -> list[str]:
        """Return the networks a change of which awaits confirmation.

        A network merged into another is read back through that one.
        """
        return [
            key
            for key, change in self._changes.items()
            if change.follows is None and self.is_unconfirmed(key, store)
        ]

    async def async_record(
        self,
        extended_pan_id: str,
        until: tuple[int, int],
        store: DatasetStore,
        *,
        merged: Collection[str] = (),
        writer: tuple[str, Hashable] | None = None,
    ) -> str:
        """Record a change of the network about to be sent; return its generation.

        It is confirmed once the store holds a dataset at least as new as until.
        The networks merged into it are held along until then: their mesh may
        have left them. writer is the router it is written through.
        """
        generation = uuid4().hex
        key = extended_pan_id.lower()
        written = dt_util.utcnow().timestamp()
        deadline = time.monotonic() + UNCONFIRMED_MAX_S
        keys = [key, *(source.lower() for source in merged)]
        previous = {each: self._changes.get(each) for each in keys}
        self._changes[key] = UnconfirmedChange(
            until, generation, written, deadline, writer=writer
        )
        for source in merged:
            self._changes[source.lower()] = UnconfirmedChange(
                until, generation, written, deadline, key
            )
        try:
            await self._async_save(store)
        except Exception:
            # The caller sends nothing then: what was recorded before stays.
            for each, before in previous.items():
                if (change := self._changes.get(each)) is not None and (
                    change.generation == generation
                ):
                    if before is None:
                        del self._changes[each]
                    else:
                        self._changes[each] = before
            raise
        return generation

    async def async_restore(
        self,
        extended_pan_id: str,
        previous: UnconfirmedChange | None,
        store: DatasetStore,
    ) -> None:
        """Put back what was recorded before a change that was refused unsent."""
        key = extended_pan_id.lower()
        if previous is None:
            self._changes.pop(key, None)
        else:
            self._changes[key] = previous
        await self._async_save(store)

    async def async_drop(
        self, extended_pan_id: str, generation: str, store: DatasetStore
    ) -> None:
        """Drop a change that turned out not to have landed, unless a newer one replaced it.

        A network merged into another goes with that one's change only.
        """
        key = extended_pan_id.lower()
        if (
            (change := self._changes.get(key)) is not None
            and change.generation == generation
            and change.follows is None
        ):
            del self._changes[key]
            await self._async_save(store)

    async def _async_save(self, store: DatasetStore) -> None:
        # Changes done with are dropped from disk, a confirmed one once the
        # dataset confirming it is on disk too: imports save the store later.
        done = {
            key: change
            for key, change in self._changes.items()
            if not self.is_unconfirmed(key, store)
        }
        if done:
            await store.async_save()
        for key, change in done.items():
            # Unless another change was recorded meanwhile.
            if self._changes.get(key) is change:
                del self._changes[key]
        # A save cut off would land after the next one and undo it.
        await asyncio.shield(
            self._store.async_save(
                {
                    key: {
                        "until": list(change.until),
                        "written": change.written,
                        "generation": change.generation,
                    }
                    | ({} if change.follows is None else {"follows": change.follows})
                    | (
                        {}
                        if change.writer is None
                        else {"writer": [change.writer[0], change.writer[1]]}
                    )
                    for key, change in self._changes.items()
                }
            )
        )


def _hashable(value: Any) -> Hashable:
    """Return a router key as saved, a list made a tuple again."""
    return (
        tuple(_hashable(each) for each in value) if isinstance(value, list) else value
    )


@singleton(UNCONFIRMED_CHANGES_KEY, async_=True)
async def async_get_unconfirmed_changes(hass: HomeAssistant) -> UnconfirmedChanges:
    """Return the changes awaiting confirmation, loading them on first use."""
    changes = UnconfirmedChanges(hass)
    await changes.async_load()
    return changes


@callback
def async_read_back_later(
    hass: HomeAssistant,
    read_back: Callable[[], Coroutine[Any, Any, bool]],
    delay: float,
    name: str,
    *,
    unconfirmed: Callable[[], bool] | None = None,
    not_landed: Callable[[], Coroutine[Any, Any, None]] | None = None,
    done: CALLBACK_TYPE | None = None,
) -> CALLBACK_TYPE:
    """Read a border router back once a change it may have taken is through.

    read_back stores the dataset the router runs and returns whether there is
    nothing left to read back. Until then, or while it raises, it is tried
    again a few times. A router that still runs nothing newer then, though it
    was read, did not take the change: not_landed is awaited. One that could
    not be read, or whose change not_landed keeps, is tried on, more slowly,
    while unconfirmed says its change awaits confirmation; done is called once
    it ends. Return a function that calls it off, a read under way included.
    """
    cancel: CALLBACK_TYPE | None = None
    task: asyncio.Task[None] | None = None
    tries = 0
    scheduled = False

    async def attempt() -> None:
        nonlocal scheduled
        scheduled = False
        try:
            await attempt_once()
        finally:
            if not scheduled and done is not None:
                done()

    async def attempt_once() -> None:
        nonlocal tries
        tries += 1
        try:
            if await read_back():
                return
        except HomeAssistantError as err:
            _LOGGER.debug("Could not read back %s: %s", name, err)
            if tries < READ_BACK_TRIES:
                schedule(READ_BACK_RETRY_S)
            elif unconfirmed is not None and unconfirmed():
                schedule(READ_BACK_SLOW_RETRY_S)
            return
        if tries < READ_BACK_TRIES:
            schedule(READ_BACK_RETRY_S)
        elif not_landed is not None:
            await not_landed()
            # Kept, as when another router could not be read.
            if unconfirmed is not None and unconfirmed():
                schedule(READ_BACK_SLOW_RETRY_S)

    @callback
    def run(_now: datetime) -> None:
        nonlocal task
        task = hass.async_create_background_task(attempt(), f"read back {name}")

    @callback
    def schedule(seconds: float) -> None:
        nonlocal cancel, scheduled
        scheduled = True
        cancel = async_call_later(hass, seconds, run)

    @callback
    def call_off() -> None:
        if cancel is not None:
            cancel()
        if task is not None:
            task.cancel()

    schedule(delay)
    return call_off
