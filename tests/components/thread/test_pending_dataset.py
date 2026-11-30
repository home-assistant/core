"""Test the pending dataset bookkeeping shared by border router integrations."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.components.thread import (
    async_dataset_change_lock,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_run_dataset_change,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.components.thread.pending_dataset import (
    LATE_TAKE_S,
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
)
from homeassistant.core import CoreState, HassJob, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

XPAN_A = "f642646da209b1c0"
XPAN_B = "1111111122222222"


async def _write_fails() -> None:
    raise HomeAssistantError("write failed")


async def _write_ok() -> None:
    pass


async def test_write_opens_every_network(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A write opens the window of every network it names, case-insensitively."""
    windows = await async_get_propagation_windows(hass)

    async def write() -> None:
        # Wide enough for the write and a leader taking it late.
        assert windows.seconds_left(XPAN_A) == 300 + 60 + LATE_TAKE_S
        assert windows.seconds_left(XPAN_B) == 300 + 60 + LATE_TAKE_S

    await windows.async_write(
        (XPAN_A.upper(), XPAN_B),
        300,
        write,
        write_timeout=60,
        in_flight=pytest.fail,
    )

    assert windows.seconds_left(XPAN_A) == 300
    assert windows.seconds_left(XPAN_B.upper()) == 300
    # On disk with its deadline on the wall clock, and its length.
    until = pytest.approx(dt_util.utcnow().timestamp() + 300, abs=1)
    assert hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"] == {
        XPAN_A: [until, 300],
        XPAN_B: [until, 300],
    }


@pytest.mark.parametrize(
    ("in_flight", "left"), [(True, 300 + 60 + LATE_TAKE_S), (False, 0)]
)
async def test_failed_write(hass: HomeAssistant, in_flight: bool, left: int) -> None:
    """A failed write keeps the windows opened before it only while it may propagate."""
    windows = await async_get_propagation_windows(hass)

    async def may_propagate(err: HomeAssistantError) -> bool:
        assert str(err) == "write failed"
        return in_flight

    with pytest.raises(HomeAssistantError, match="write failed"):
        await windows.async_write(
            (XPAN_A, XPAN_B),
            300,
            _write_fails,
            write_timeout=60,
            in_flight=may_propagate,
        )

    assert windows.seconds_left(XPAN_A) == left
    assert windows.seconds_left(XPAN_B) == left


async def test_an_early_failure_keeps_the_window_opened_before_the_write(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A write that failed early may still reach the leader as late as one answered late."""
    windows = await async_get_propagation_windows(hass)

    async def disconnects() -> None:
        freezer.tick(10)
        raise HomeAssistantError("disconnected")

    async def may_propagate(err: HomeAssistantError) -> bool:
        return True

    with pytest.raises(HomeAssistantError, match="disconnected"):
        await windows.async_write(
            (XPAN_A,), 300, disconnects, write_timeout=60, in_flight=may_propagate
        )

    assert windows.seconds_left(XPAN_A) == 300 + 60 + LATE_TAKE_S - 10


async def test_failed_write_restores_each_window(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write that sent nothing hands back each network's earlier window."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        "data": {XPAN_A: [dt_util.utcnow().timestamp() + 100, 100]},
    }
    windows = await async_get_propagation_windows(hass)

    async def not_sent(err: HomeAssistantError) -> bool:
        return False

    with pytest.raises(HomeAssistantError):
        await windows.async_write(
            (XPAN_A, XPAN_B),
            300,
            _write_fails,
            write_timeout=60,
            in_flight=not_sent,
        )

    assert windows.seconds_left(XPAN_A) == 100
    assert windows.seconds_left(XPAN_B) == 0
    freezer.tick(101)
    assert windows.seconds_left(XPAN_A) == 0


async def test_dataset_lock_is_shared(hass: HomeAssistant) -> None:
    """Every caller gets the same lock."""
    assert async_get_dataset_lock(hass) is async_get_dataset_lock(hass)


async def test_a_change_under_way_finishes_when_its_caller_is_cancelled(
    hass: HomeAssistant,
) -> None:
    """Cancelling the caller lets a change under way finish, holding the lock."""
    writing = asyncio.Event()
    release = asyncio.Event()
    done = False

    async def change() -> None:
        nonlocal done
        async with async_get_dataset_lock(hass):
            writing.set()
            await release.wait()
            done = True

    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await writing.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    # The change keeps the lock until it is through.
    assert async_get_dataset_lock(hass).locked()
    release.set()
    # Taken once the change is done.
    async with async_get_dataset_lock(hass):
        pass
    assert done


async def test_a_change_failing_once_its_caller_is_cancelled_is_logged(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure nobody waits for any more is logged."""
    writing = asyncio.Event()
    release = asyncio.Event()

    async def change() -> None:
        async with async_dataset_change_lock(hass):
            writing.set()
            await release.wait()
            raise HomeAssistantError("write failed")

    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await writing.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    await hass.async_block_till_done()

    assert "Thread dataset change failed" in caplog.text
    assert "write failed" in caplog.text


async def test_stopping_waits_for_a_change_under_way(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Stopping waits for a change holding the lock to finish, and no longer."""
    writing = asyncio.Event()
    release = asyncio.Event()

    async def change() -> None:
        async with async_dataset_change_lock(hass):
            writing.set()
            await release.wait()

    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await writing.wait()
    stop = asyncio.create_task(hass.async_stop(force=True))
    for _ in range(20):
        await asyncio.sleep(0)
    # Nothing is stopped before the change is through.
    assert hass.state is CoreState.running
    release.set()
    await stop
    await caller
    assert "Timed out waiting for shutdown jobs" not in caplog.text


async def test_a_change_asked_for_while_stopping_is_refused(
    hass: HomeAssistant,
) -> None:
    """Once shutdown jobs run, a new change would be waited for by none of them."""
    assert await async_setup_component(hass, DOMAIN, {})
    started = False
    refused: HomeAssistantError | None = None

    async def change() -> None:
        nonlocal started
        started = True

    async def ask_while_stopping() -> None:
        nonlocal refused
        try:
            await async_run_dataset_change(hass, change)
        except HomeAssistantError as err:
            refused = err

    hass.async_add_shutdown_job(HassJob(ask_while_stopping))
    await hass.async_stop(force=True)

    assert refused is not None
    assert refused.translation_key == "stopping"
    assert not started


async def test_a_change_waiting_for_the_lock_is_refused_once_stopping(
    hass: HomeAssistant,
) -> None:
    """Stopping does not wait for a change queued on the lock, which is then refused.

    The lock is held by router setup or a config flow, which no shutdown job
    waits for.
    """
    started = False

    async def change() -> None:
        nonlocal started
        async with async_dataset_change_lock(hass):
            started = True

    lock = async_get_dataset_lock(hass)
    await lock.acquire()
    caller = asyncio.create_task(async_run_dataset_change(hass, change))
    await asyncio.sleep(0)
    stop = asyncio.create_task(hass.async_stop(force=True))
    for _ in range(20):
        if hass.state is not CoreState.running:
            break
        await asyncio.sleep(0)
    # The shutdown jobs are through while the lock is held.
    assert hass.state is CoreState.stopping
    lock.release()
    await stop

    with pytest.raises(HomeAssistantError) as exc_info:
        await caller
    assert exc_info.value.translation_key == "stopping"
    assert not started


async def test_a_window_not_saved_is_handed_back(hass: HomeAssistant) -> None:
    """Nothing is sent when the window cannot be saved, whatever in_flight says."""
    windows = await async_get_propagation_windows(hass)
    written = False
    in_flight = AsyncMock(return_value=True)

    async def write() -> None:
        nonlocal written
        written = True

    with (
        patch(
            "homeassistant.components.thread.pending_dataset.Store.async_save",
            side_effect=[WriteError("disk full"), None],
        ),
        pytest.raises(WriteError),
    ):
        await windows.async_write(
            (XPAN_A,), 300, write, write_timeout=60, in_flight=in_flight
        )

    assert not written
    in_flight.assert_not_awaited()
    assert windows.seconds_left(XPAN_A) == 0


async def test_a_write_past_its_timeout_is_given_up(hass: HomeAssistant) -> None:
    """A write that outlasts its timeout may still land: the window stays open."""
    windows = await async_get_propagation_windows(hass)
    never = asyncio.Event()

    async def write() -> None:
        await never.wait()

    async def in_flight(err: HomeAssistantError) -> bool:
        raise AssertionError("not asked")

    async with asyncio.timeout(1):
        with pytest.raises(HomeAssistantError) as exc_info:
            await windows.async_write(
                (XPAN_A,), 300, write, write_timeout=0.01, in_flight=in_flight
            )

    assert exc_info.value.translation_key == "pending_dataset_write_timed_out"
    assert exc_info.value.__cause__ is None
    # What is left of the window opened before the write.
    assert windows.seconds_left(XPAN_A) == 300 + LATE_TAKE_S


async def test_the_write_timeout_covers_the_first_save(hass: HomeAssistant) -> None:
    """A save outlasting the write's timeout gives the write up before it starts.

    The write is given up without a second save; the first one goes on.
    """
    windows = await async_get_propagation_windows(hass)
    written = False
    release = asyncio.Event()
    saved = asyncio.Event()

    async def slow_save(data: Any) -> None:
        await release.wait()
        saved.set()

    async def write() -> None:
        nonlocal written
        written = True

    with patch(
        "homeassistant.components.thread.pending_dataset.Store.async_save",
        side_effect=slow_save,
    ) as save:
        async with asyncio.timeout(1):
            with pytest.raises(HomeAssistantError) as exc_info:
                await windows.async_write(
                    (XPAN_A,), 300, write, write_timeout=0.01, in_flight=pytest.fail
                )

        assert exc_info.value.translation_key == "pending_dataset_write_timed_out"
        assert not written
        assert save.call_count == 1
        release.set()
        await saved.wait()


@pytest.mark.parametrize("shift", [timedelta(days=-30), timedelta(days=30)])
async def test_setting_the_clock_does_not_move_a_window(
    hass: HomeAssistant, shift: timedelta
) -> None:
    """A window counts down on the monotonic clock, whatever the wall clock says."""
    windows = await async_get_propagation_windows(hass)
    await windows.async_write(
        (XPAN_A,), 300, _write_ok, write_timeout=60, in_flight=pytest.fail
    )

    with patch(
        "homeassistant.components.thread.pending_dataset.dt_util.utcnow",
        return_value=dt_util.utcnow() + shift,
    ):
        assert windows.seconds_left(XPAN_A) == 300


async def test_a_window_loaded_from_disk_is_capped_at_its_length(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A window saved while the clock was ahead has no more left than its length."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        "data": {XPAN_A: [(dt_util.utcnow() + timedelta(days=30)).timestamp(), 300]},
    }
    windows = await async_get_propagation_windows(hass)

    assert windows.seconds_left(XPAN_A) == 300


async def test_closed_windows_are_dropped_from_disk(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A window that has closed is not saved again."""
    windows = await async_get_propagation_windows(hass)
    await windows.async_write(
        (XPAN_A,), 100, _write_ok, write_timeout=60, in_flight=pytest.fail
    )
    freezer.tick(101)

    await windows.async_write(
        (XPAN_B,), 300, _write_ok, write_timeout=60, in_flight=pytest.fail
    )

    assert set(hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"]) == {XPAN_B}
