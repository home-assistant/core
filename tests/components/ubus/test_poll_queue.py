"""Tests for the shared poll queue (DESIGN.md §4, §6)."""

import asyncio
from typing import Any
from unittest.mock import MagicMock

from aioubus import UbusError
import pytest

from homeassistant.components.ubus.const import MAX_CONCURRENT_POLLS
from homeassistant.components.ubus.poll_queue import STALE_OUTCOME, PollQueue
from homeassistant.core import HomeAssistant


class Gate:
    """A poll whose completion the test controls."""

    def __init__(self, result: Any = "result") -> None:
        """Initialize the gate."""
        self.result = result
        self.event = asyncio.Event()
        self.calls = 0

    async def __call__(self) -> Any:
        """Wait for the test to release, then return the result."""
        self.calls += 1
        await self.event.wait()
        return self.result


async def _fill_cap(
    hass: HomeAssistant, queue: PollQueue
) -> tuple[list[Gate], list[MagicMock]]:
    """Fill the installation-wide cap with blocked polls and let them start."""
    gates: list[Gate] = []
    callbacks: list[MagicMock] = []
    for index in range(MAX_CONCURRENT_POLLS):
        gate = Gate()
        callback = MagicMock()
        gates.append(gate)
        callbacks.append(callback)
        queue.submit(f"10.0.0.{index}", "sig", gate, callback)
    await hass.async_block_till_done()
    return gates, callbacks


@pytest.mark.parametrize(
    ("deferred_address", "first_signature", "second_signature", "head"),
    [
        pytest.param("10.0.1.0", "sig", "sig", "10.0.1.0", id="equal_keeps_place"),
        pytest.param("10.0.1.0", "sig", "other", "10.0.1.1", id="changed_moves_tail"),
    ],
)
async def test_deferred_fifo_rules(
    hass: HomeAssistant,
    deferred_address: str,
    first_signature: str,
    second_signature: str,
    head: str,
) -> None:
    """Test the deferred FIFO's no-dupe rules and arrival order."""
    queue = PollQueue(hass)
    gates, _ = await _fill_cap(hass, queue)

    first = Gate()
    queue.submit(deferred_address, first_signature, first, MagicMock())
    second = Gate()
    queue.submit("10.0.1.1", "sig", second, MagicMock())
    await hass.async_block_till_done()
    assert queue.deferred(deferred_address)
    assert queue.deferred("10.0.1.1")

    # Re-submit the deferred address under another signature.
    resubmit = Gate()
    queue.submit(deferred_address, second_signature, resubmit, MagicMock())
    await hass.async_block_till_done()

    # Settle one in-flight poll: the freed slot goes to the FIFO head.
    gates[0].event.set()
    await hass.async_block_till_done()
    assert queue.in_flight(head)
    assert not queue.deferred(head)


async def test_cap_defers_and_settle_drains_fifo(hass: HomeAssistant) -> None:
    """Test the installation-wide cap and that a settle drains the FIFO head."""
    queue = PollQueue(hass)
    gates, callbacks = await _fill_cap(hass, queue)
    assert len(queue.running) == MAX_CONCURRENT_POLLS

    extra = Gate()
    callback = MagicMock()
    queue.submit("10.0.1.9", "sig", extra, callback)
    await hass.async_block_till_done()
    assert queue.deferred("10.0.1.9")
    assert not queue.in_flight("10.0.1.9")

    gates[1].event.set()
    await hass.async_block_till_done()
    assert queue.in_flight("10.0.1.9")
    assert not queue.deferred("10.0.1.9")
    assert extra.calls == 1
    # The settled poll's callback got its result; the drained one is running.
    callbacks[1].assert_called_once_with("result")


async def test_in_flight_submit_is_skipped_and_answered_on_settle(
    hass: HomeAssistant,
) -> None:
    """A re-submit under the same settings is skipped, then answered.

    The running poll's result answers it on settle (§4, PollQueue).
    """
    queue = PollQueue(hass)
    gate = Gate("r1")
    first = MagicMock()
    queue.submit("10.0.0.1", "sig", gate, first)
    await hass.async_block_till_done()
    assert queue.in_flight("10.0.0.1")

    skipped_callback = MagicMock()
    queue.submit("10.0.0.1", "sig", Gate("never"), skipped_callback)
    await hass.async_block_till_done()
    # Mutual exclusion: the re-submit neither started nor joined the FIFO.
    assert queue.was_skipped("10.0.0.1")
    assert not queue.deferred("10.0.0.1")

    gate.event.set()
    await hass.async_block_till_done()
    first.assert_called_once_with("r1")
    # Same settings, so the running poll answers the skip with its result.
    skipped_callback.assert_called_once_with("r1")
    assert not queue.was_skipped("10.0.0.1")
    assert gate.calls == 1


async def test_skip_across_signature_change_is_answered_stale(
    hass: HomeAssistant,
) -> None:
    """A skip that crossed a signature change is answered with the stale marker.

    The running poll's outcome belongs to the superseded settings, so the
    skipped submitter — re-submitted under new ones — is never handed that
    result or its exception; it gets STALE_OUTCOME and chases (§4, PollQueue).
    """
    queue = PollQueue(hass)
    release = asyncio.Event()

    async def running() -> None:
        await release.wait()
        raise UbusError("boom")

    first = MagicMock()
    queue.submit("10.0.0.1", "sig", running, first)
    await hass.async_block_till_done()
    assert queue.in_flight("10.0.0.1")

    skipped_callback = MagicMock()
    queue.submit("10.0.0.1", "sig2", Gate("never"), skipped_callback)
    await hass.async_block_till_done()
    assert queue.was_skipped("10.0.0.1")

    release.set()
    await hass.async_block_till_done()
    # The running poll raised under "sig": its failure is its own.
    assert isinstance(first.call_args.args[0], UbusError)
    # The skip crossed to "sig2": it is answered with the stale marker, never
    # the superseded poll's exception.
    skipped_callback.assert_called_once_with(STALE_OUTCOME)
    assert not queue.was_skipped("10.0.0.1")


def _raising_callback(outcome: Any) -> None:
    """A result callback that raises on settlement."""
    raise RuntimeError("callback blew up")


async def test_a_raising_callback_still_answers_the_skip_and_drains(
    hass: HomeAssistant,
) -> None:
    """A result callback that raises must not strand the skip record or the slot.

    The skip is answered and the freed slot spent on the FIFO head whatever
    the primary callback does — a broken callback must not stall the deferred
    polls behind it (§4, PollQueue).
    """
    queue = PollQueue(hass)
    gates: list[Gate] = []
    for index in range(MAX_CONCURRENT_POLLS):
        gate = Gate()
        gates.append(gate)
        callback = _raising_callback if index == 0 else MagicMock()
        queue.submit(f"10.0.0.{index}", "sig", gate, callback)
    await hass.async_block_till_done()

    skipped_callback = MagicMock()
    queue.submit("10.0.0.0", "sig", Gate("never"), skipped_callback)
    await hass.async_block_till_done()
    assert queue.was_skipped("10.0.0.0")

    extra = Gate()
    queue.submit("10.0.1.9", "sig", extra, MagicMock())
    await hass.async_block_till_done()
    assert queue.deferred("10.0.1.9")

    gates[0].event.set()
    await hass.async_block_till_done()

    # The skip is answered and the slot spent on the FIFO head, though the
    # primary callback raised.
    skipped_callback.assert_called_once_with("result")
    assert not queue.was_skipped("10.0.0.0")
    assert queue.in_flight("10.0.1.9")
    assert not queue.deferred("10.0.1.9")
    assert extra.calls == 1


async def test_poll_error_is_delivered_to_the_callback(hass: HomeAssistant) -> None:
    """Test a raising poll settles with its exception."""
    queue = PollQueue(hass)

    async def boom() -> None:
        raise UbusError("boom")

    callback = MagicMock()
    queue.submit("10.0.0.1", "sig", boom, callback)
    await hass.async_block_till_done()
    callback.assert_called_once()
    assert isinstance(callback.call_args.args[0], UbusError)


async def test_deferred_poll_starts_under_its_own_settings(
    hass: HomeAssistant,
) -> None:
    """Test the FIFO head starts with the submit's poll function and callback."""
    queue = PollQueue(hass)
    gates, _ = await _fill_cap(hass, queue)

    deferred_gate = Gate("late")
    deferred_callback = MagicMock()
    queue.submit("10.0.1.5", "sig", deferred_gate, deferred_callback)
    await hass.async_block_till_done()

    gates[0].event.set()
    await hass.async_block_till_done()
    assert queue.in_flight("10.0.1.5")
    deferred_gate.event.set()
    await hass.async_block_till_done()
    deferred_callback.assert_called_once_with("late")
