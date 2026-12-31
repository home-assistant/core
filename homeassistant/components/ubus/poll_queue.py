"""The shared poll queue — sole owner of in-flight polls and of the deferred FIFO.

A singleton per Home Assistant instance, created lazily on first use and never
replaced; it outlives every config entry and every coordinator (DESIGN.md §4).
It knows no routers, no presence, no coordinators, no deadlines: it schedules
polls, enforces the installation-wide cap, and spends each freed slot on the
longest-waiting deferred submit.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MAX_CONCURRENT_POLLS

_LOGGER = logging.getLogger(__name__)

# A poll is an opaque zero-argument coroutine returning its result, or raising.
PollFunc = Callable[[], Awaitable[Any]]
# The result callback receives the poll's result, or the exception it raised.
ResultCallback = Callable[[Any], None]
# Handed to a skipped submitter when the in-flight poll that answered it was
# made under *different settings*: the outcome belongs to the superseded
# configuration, so the coordinator discards it and chases rather than applying
# a stale result — or a stale failure — to the new settings (§4, PollQueue).
STALE_OUTCOME = object()


@dataclass(slots=True)
class _Submit:
    """One router's submit: what to poll, under which settings, and who to call."""

    address: str
    signature: str
    poll: PollFunc
    callback: ResultCallback
    submitted_at: Any = None


class PollQueue:
    """Schedule polls across every zone entry under one installation-wide cap."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the queue."""
        self._hass = hass
        # address -> the running submit
        self._in_flight: dict[str, _Submit] = {}
        # address -> the deferred submit, in arrival order (one entry per address)
        self._fifo: dict[str, _Submit] = {}
        # address -> the most recent submit skipped past an in-flight poll
        self._skips: dict[str, _Submit] = {}

    # -- public interface (DESIGN.md §4) ----------------------------------

    def submit(
        self,
        address: str,
        signature: str,
        poll: PollFunc,
        callback: ResultCallback,
    ) -> None:
        """Start a poll for this address with this callback, or defer or skip it.

        At most one poll per address runs at a time. A submit that arrives while
        the address is already in flight is skipped and recorded — the running
        poll answers for that address, and the record is what lets the follow-up
        chase recover a re-submit skipped past a reconfigure. A submit that
        arrives with the cap full joins the deferred FIFO's tail.
        """
        now = dt_util.utcnow()
        if address in self._in_flight:
            _LOGGER.debug(
                "Poll for %s is already in flight; recording the skip", address
            )
            self._skips[address] = _Submit(address, signature, poll, callback, now)
            return
        if len(self._in_flight) >= MAX_CONCURRENT_POLLS:
            _LOGGER.debug("Poll cap reached; deferring %s to the FIFO", address)
            self._defer(address, signature, poll, callback, now)
            return
        self._start(_Submit(address, signature, poll, callback, now))

    def in_flight(self, address: str) -> bool:
        """Return whether a poll for this address is running."""
        return address in self._in_flight

    @property
    def running(self) -> frozenset[str]:
        """Return the addresses that have a poll in flight."""
        return frozenset(self._in_flight)

    def was_skipped(self, address: str) -> bool:
        """Return whether a submit for this address was skipped past an in-flight poll."""
        return address in self._skips

    def deferred(self, address: str) -> bool:
        """Return whether a submit for this address is waiting in the FIFO."""
        return address in self._fifo

    # -- internals ---------------------------------------------------------

    def _defer(
        self,
        address: str,
        signature: str,
        poll: PollFunc,
        callback: ResultCallback,
        now: Any,
    ) -> None:
        """Join the deferred FIFO, no dupes, one entry per address, arrival order."""
        existing = self._fifo.get(address)
        if existing is not None:
            if existing.signature == signature:
                # An equal re-submit keeps the existing slot (and its place in
                # the arrival order), now carrying the new submit's callback.
                self._fifo[address] = _Submit(address, signature, poll, callback, now)
                return
            # A re-submit under a different signature: the wait belonged to work
            # that no longer exists, so the old entry loses its spot and the new
            # one joins at the tail.
            del self._fifo[address]
        self._fifo[address] = _Submit(address, signature, poll, callback, now)

    def _start(self, submit: _Submit) -> None:
        """Begin running a poll for this address."""
        self._in_flight[submit.address] = submit
        # An address sits in at most one structure: starting drops any deferred.
        self._fifo.pop(submit.address, None)
        self._hass.async_create_background_task(
            self._run(submit), f"{DOMAIN}_poll_{submit.address}"
        )

    async def _run(self, submit: _Submit) -> None:
        """Run the poll, then settle it with the result or the error."""
        try:
            outcome: Any = await submit.poll()
        except Exception as err:  # noqa: BLE001 — the error is delivered to the callback
            outcome = err
        try:
            self._settle(submit, outcome)
        except Exception:
            _LOGGER.exception("Error settling the poll for %s", submit.address)

    def _settle(self, submit: _Submit, outcome: Any) -> None:
        """Hand the outcome to the submitter, answer any skip, then spend the slot.

        A callback that raises must not strand the skip record or the freed
        slot: the record is popped up front, and the skip's answer and the
        drainage run in nested finallys.
        """
        if self._in_flight.get(submit.address) is submit:
            del self._in_flight[submit.address]
        # The running poll answers for the skipped submitter too — but only with
        # an outcome that belongs to *its* settings. A skip recorded under a
        # different signature gets the stale marker, never the superseded poll's
        # result or exception, so a reconfigure mid-poll is discarded and chased
        # instead of applied to the new settings (§4, PollQueue). The settle is
        # what tells the follow-up chase it may re-submit.
        skipped = self._skips.pop(submit.address, None)
        try:
            submit.callback(outcome)
        finally:
            try:
                if skipped is not None:
                    skipped.callback(
                        outcome
                        if skipped.signature == submit.signature
                        else STALE_OUTCOME
                    )
            finally:
                self._drain()

    def _drain(self) -> None:
        """Spend the freed slot on the FIFO head, the longest-waiting submit."""
        if not self._fifo or len(self._in_flight) >= MAX_CONCURRENT_POLLS:
            return
        address = next(iter(self._fifo))
        submit = self._fifo.pop(address)
        self._start(submit)
