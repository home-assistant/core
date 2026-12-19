"""The single poll queue every ubus coordinator submits its routers to.

The queue is the sole owner of the in-flight poll state: at most one
poll per router host, and at most MAX_CONCURRENT_POLLS across every
coordinator, so the concurrency budget is its pending count at any
instant. A submit the queue ignores logs a warning naming the host and
the reason; the host polls on the next submit. A started poll settles
on the event loop, where the settle callback drops the host from the
pending list, hands the view or failure to the submitter, and notifies
the settle listeners, so a router's response is applied the moment it
lands and the slot a settle frees is spent at once — by the submitter's
coordinator, or by another's when that one has shut down or its result
stands for no router.
"""

import asyncio
from collections.abc import Callable
import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback

from .const import DATA_UBUS_POLL_QUEUE

if TYPE_CHECKING:
    from .coordinator import ClientView, _UbusHost

_LOGGER = logging.getLogger(__name__)

# The shared executor serves every integration, so the queue caps the
# polls it runs: a router beyond the cap waits its next submit instead
# of queueing a poll that occupies a shared worker.
MAX_CONCURRENT_POLLS = 8


class PollQueue:
    """Run the routers' polls, one per host at a time, under one cap.

    The queue knows nothing about presence, outcomes, coordinators or
    deadlines: it takes a host and a callback and owns the in-flight
    state, so nothing else in the integration has to track which
    polls are running. A poll is never cancelled: it settles, and its
    result is applied or discarded by the submitter's callback.

    The queue notifies its settle listeners at every poll's settle,
    so the coordinators can spend the slot a settle frees on their
    cap-deferred routers — including when the settling poll belongs
    to a coordinator that has shut down, whose result stands for no
    router and would otherwise leave the freed slot unspent.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the queue.

        The pending polls are keyed by the host they poll: one poll
        per host at most, since poll() is not reentrant per host.
        """
        self._hass = hass
        self._pending: dict[
            str,
            tuple[
                asyncio.Future[ClientView],
                Callable[[ClientView | None, BaseException | None], None],
            ],
        ] = {}
        self._settle_listeners: set[Callable[[], None]] = set()

    @property
    def concurrency(self) -> int:
        """Return how many polls are in flight right now."""
        return len(self._pending)

    @callback
    def async_add_settle_listener(self, listener: Callable[[], None]) -> None:
        """Register a callback run at every poll's settle.

        The listeners are the coordinators' drains: each one spends
        the slot a settle frees on its own cap-deferred routers, so
        the drains do not stand on the settling poll's coordinator,
        which may have shut down or hold no deferrals.
        """
        self._settle_listeners.add(listener)

    @callback
    def async_remove_settle_listener(self, listener: Callable[[], None]) -> None:
        """Unregister a settle listener, as its coordinator shuts down."""
        self._settle_listeners.discard(listener)

    @callback
    def submit(
        self,
        host: _UbusHost,
        on_result: Callable[[ClientView | None, BaseException | None], None],
    ) -> asyncio.Future[ClientView] | None:
        """Start the host's poll unless the cap is full or it is in flight.

        Returns the started poll, or None when the submit was skipped;
        a skipped host polls on the next submit.
        """
        if len(self._pending) >= MAX_CONCURRENT_POLLS:
            # Deferred by the cap, not failed: the settle which frees a
            # slot drains this router at once, so a healthy setup hits
            # the cap routinely and the skip is not a warning.
            _LOGGER.debug(
                "Skipping poll of %s: %d router polls are in flight",
                host.host,
                MAX_CONCURRENT_POLLS,
            )
            return None
        if host.host in self._pending:
            _LOGGER.warning(
                "Skipping poll of %s: a poll for it is already in flight",
                host.host,
            )
            return None
        poll = self._hass.async_add_executor_job(host.poll)
        self._pending[host.host] = (poll, on_result)

        def _settled(poll: asyncio.Future[ClientView]) -> None:
            """Drop the host, hand the poll to its submitter, and notify."""
            entry = self._pending.pop(host.host, None)
            if entry is None:
                return
            if poll.cancelled():
                on_result(None, asyncio.CancelledError())
            elif (exc := poll.exception()) is not None:
                on_result(None, exc)
            else:
                on_result(poll.result(), None)
            for listener in tuple(self._settle_listeners):
                listener()

        poll.add_done_callback(_settled)
        return poll

    @callback
    def async_pending_poll(self, host: str) -> asyncio.Future[ClientView] | None:
        """Return the host's in-flight poll, if it has one."""
        entry = self._pending.get(host)
        return entry[0] if entry is not None else None

    @callback
    def async_pending_polls(self) -> frozenset[asyncio.Future[ClientView]]:
        """Return the polls in flight, as futures."""
        return frozenset(poll for poll, _ in self._pending.values())


def poll_queue(hass: HomeAssistant) -> PollQueue:
    """Return the poll queue, creating it if absent.

    The queue is never replaced: it outlives the coordinators that
    submit through it, so a poll a passed tick or a reloaded entry
    started is still trackable when the next one submits.
    """
    if (queue := hass.data.get(DATA_UBUS_POLL_QUEUE)) is None:
        queue = hass.data[DATA_UBUS_POLL_QUEUE] = PollQueue(hass)
    return queue
