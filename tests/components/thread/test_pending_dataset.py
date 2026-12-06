"""Test the pending dataset bookkeeping shared by border router integrations."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.thread import (
    after,
    async_add_dataset,
    async_dataset_change_lock,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    async_run_dataset_change,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.components.thread.pending_dataset import (
    LATE_TAKE_S,
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
    READ_BACK_RETRY_S,
    READ_BACK_SLOW_RETRY_S,
    READ_BACK_TRIES,
    UNCONFIRMED_CHANGES_STORAGE_KEY,
    UNCONFIRMED_CHANGES_STORAGE_VERSION,
    UNCONFIRMED_MAX_S,
    async_read_back_later,
)
from homeassistant.core import CoreState, HassJob, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from . import DATASET_1, DATASET_1_LARGER_TIMESTAMP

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


async def test_unconfirmed_changes(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change awaits confirmation until the store reaches it, or ages out."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    newest = store.async_newest_timestamp(xpan)
    assert newest is not None
    changes = await async_get_unconfirmed_changes(hass)

    await changes.async_record(xpan, after(newest), store)
    assert changes.is_unconfirmed(xpan.upper(), store)
    assert changes.networks(store) == [xpan.lower()]
    assert xpan.lower() in hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY]["data"]

    # Confirmed once the store holds a dataset at least as new.
    await async_add_dataset(hass, "test", DATASET_1_LARGER_TIMESTAMP)
    assert not changes.is_unconfirmed(xpan, store)

    await changes.async_record(xpan, (1000, 0), store)
    freezer.tick(UNCONFIRMED_MAX_S + 1)
    assert not changes.is_unconfirmed(xpan, store)


async def test_a_read_back_drops_only_its_own_change(hass: HomeAssistant) -> None:
    """A change replaced by a newer one is not dropped by the older one's read-back."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    changes = await async_get_unconfirmed_changes(hass)

    first = await changes.async_record(xpan, (1000, 0), store)
    second = await changes.async_record(xpan, (1001, 0), store)
    await changes.async_drop(xpan, first, store)
    assert changes.is_unconfirmed(xpan, store)

    await changes.async_drop(xpan, second, store)
    assert not changes.is_unconfirmed(xpan, store)


@pytest.mark.parametrize("recorded_before", [False, True])
async def test_a_change_whose_save_fails_puts_the_previous_one_back(
    hass: HomeAssistant, recorded_before: bool
) -> None:
    """Nothing is sent after a failed save, so nothing of it is held."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    changes = await async_get_unconfirmed_changes(hass)
    if recorded_before:
        await changes.async_record(xpan, (1000, 0), store)
    previous = changes.get(xpan)

    with (
        patch(
            "homeassistant.components.thread.pending_dataset.Store.async_save",
            side_effect=OSError("disk full"),
        ),
        pytest.raises(OSError),
    ):
        await changes.async_record(xpan, (1001, 0), store)

    assert changes.get(xpan) == previous


async def test_a_merge_whose_save_fails_holds_neither_network(
    hass: HomeAssistant,
) -> None:
    """The networks merged in go back along with the one changed."""
    store = await async_get_store(hass)
    changes = await async_get_unconfirmed_changes(hass)

    with (
        patch(
            "homeassistant.components.thread.pending_dataset.Store.async_save",
            side_effect=OSError("disk full"),
        ),
        pytest.raises(OSError),
    ):
        await changes.async_record(XPAN_A, (1000, 0), store, merged=[XPAN_B])

    assert changes.get(XPAN_A) is None
    assert changes.get(XPAN_B) is None


async def test_a_read_back_tells_when_it_is_done(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Done is called once the read-back ends, and not before."""
    answers = iter([False, True])
    done = Mock()

    async def read_back() -> bool:
        return next(answers)

    async_read_back_later(hass, read_back, 10, "router", done=done)
    freezer.tick(10)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    done.assert_not_called()

    freezer.tick(READ_BACK_RETRY_S)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    done.assert_called_once_with()


async def test_a_change_refused_unsent_puts_the_previous_one_back(
    hass: HomeAssistant,
) -> None:
    """What was recorded before a refused change is recorded again."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(xpan, (1000, 0), store)
    previous = changes.get(xpan)

    await changes.async_record(xpan, (1001, 0), store)
    await changes.async_restore(xpan, previous, store)
    assert changes.get(xpan) == previous

    await changes.async_restore(xpan, None, store)
    assert not changes.is_unconfirmed(xpan, store)


@pytest.mark.parametrize("shift", [timedelta(days=-30), timedelta(days=30)])
async def test_setting_the_clock_does_not_end_an_unconfirmed_change(
    hass: HomeAssistant, shift: timedelta
) -> None:
    """A change ages on the monotonic clock, whatever the wall clock says."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(xpan, (1000, 0), store)

    with patch(
        "homeassistant.components.thread.pending_dataset.dt_util.utcnow",
        return_value=dt_util.utcnow() + shift,
    ):
        assert changes.is_unconfirmed(xpan, store)


async def test_unconfirmed_changes_loaded_from_disk(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """A change saved before a restart is kept for what is left of its day."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id.lower()
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            xpan: {
                "until": [1000, 0],
                "written": dt_util.utcnow().timestamp() - 3600,
                "generation": "a",
            },
            # A record not understood is left out.
            "0102030405060708": [1, 0, 0],
        },
    }
    changes = await async_get_unconfirmed_changes(hass)

    assert changes.networks(store) == [xpan]
    freezer.tick(UNCONFIRMED_MAX_S - 3600 + 1)
    assert not changes.is_unconfirmed(xpan, store)


async def test_a_record_save_cut_off_goes_on(hass: HomeAssistant) -> None:
    """Calling off what records a change leaves its save running to its end."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    changes = await async_get_unconfirmed_changes(hass)
    saving = asyncio.Event()
    release = asyncio.Event()
    saved = asyncio.Event()

    async def slow_save(*_args: Any) -> None:
        saving.set()
        await release.wait()
        saved.set()

    with patch(
        "homeassistant.components.thread.pending_dataset.Store.async_save",
        side_effect=slow_save,
    ):
        task = asyncio.create_task(changes.async_record(xpan, (1000, 0), store))
        await saving.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        async with asyncio.timeout(1):
            await saved.wait()


async def test_a_confirmed_change_leaves_the_disk_after_its_dataset(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The dataset confirming a change is on disk before the change leaves it."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    newest = store.async_newest_timestamp(xpan)
    assert newest is not None
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(xpan, after(newest), store)
    # Imports save the store later.
    await async_add_dataset(hass, "test", DATASET_1_LARGER_TIMESTAMP)

    # Another network's change saves the record.
    assert xpan.lower() != XPAN_A
    await changes.async_record(XPAN_A, (1000, 0), store)

    assert xpan.lower() not in hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY]["data"]
    saved = hass_storage["thread.datasets"]["data"]["datasets"]
    assert DATASET_1_LARGER_TIMESTAMP.lower() in [
        dataset["tlv"].lower() for dataset in saved
    ]


async def test_a_change_recorded_while_the_store_saves_stays(
    hass: HomeAssistant,
) -> None:
    """Dropping a confirmed change leaves a newer one recorded meanwhile."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id
    newest = store.async_newest_timestamp(xpan)
    assert newest is not None
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(xpan, after(newest), store)
    await async_add_dataset(hass, "test", DATASET_1_LARGER_TIMESTAMP)
    save = store.async_save

    async def record_meanwhile() -> None:
        await changes.async_record(xpan, (1000, 0), store)
        await save()

    with patch.object(store, "async_save", side_effect=record_meanwhile):
        await changes.async_record(XPAN_A, (1000, 0), store)

    assert changes.is_unconfirmed(xpan, store)


async def test_a_change_kept_after_the_retries_is_read_on_slowly(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A change not_landed keeps is read again, more slowly, while unconfirmed."""
    reads = 0

    async def read_back() -> bool:
        nonlocal reads
        reads += 1
        return False

    kept = AsyncMock()
    async_read_back_later(
        hass, read_back, 0, "router", unconfirmed=lambda: True, not_landed=kept
    )
    for seconds in (0, *[READ_BACK_RETRY_S] * (READ_BACK_TRIES - 1)):
        freezer.tick(seconds)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert reads == READ_BACK_TRIES
    kept.assert_awaited_once()

    freezer.tick(READ_BACK_SLOW_RETRY_S)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert reads == READ_BACK_TRIES + 1


async def test_holds_are_kept_apart(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """A hold keeps writes off a network; each hold ends on its own."""
    windows = await async_get_propagation_windows(hass)

    async with windows.async_hold((XPAN_A.upper(),), 900) as hold:
        assert windows.seconds_left(XPAN_A) == 900
        # It is no pending dataset of the network.
        assert windows.pending_seconds_left(XPAN_A) == 0
        async with windows.async_hold((XPAN_A,), 100):
            assert windows.seconds_left(XPAN_A) == 900
        assert windows.seconds_left(XPAN_A) == 900

        freezer.tick(800)
        assert windows.seconds_left(XPAN_A) == 100
        await hold.async_extend(900)
        assert windows.seconds_left(XPAN_A) == 900
        # Kept on disk for a restart meanwhile.
        assert len(hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"]) == 1

    assert windows.seconds_left(XPAN_A) == 0
    assert hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"] == {}


async def test_a_hold_kept_past_its_move(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """A hold kept past its move stays, on disk too, until it runs out."""
    windows = await async_get_propagation_windows(hass)

    async with windows.async_hold((XPAN_A,), 900) as hold:
        hold.keep_for(300)
        freezer.tick(100)

    assert windows.seconds_left(XPAN_A) == 200
    assert windows.pending_seconds_left(XPAN_A) == 0
    assert len(hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"]) == 1

    freezer.tick(201)
    assert windows.seconds_left(XPAN_A) == 0
    # Dropped with the next change.
    async with windows.async_hold((XPAN_B,), 10):
        pass
    assert hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"] == {}


async def test_a_hold_cut_off_while_saved_is_handed_back(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A move cancelled while its hold is first saved leaves no hold behind."""
    windows = await async_get_propagation_windows(hass)
    original = Store.async_save
    saving = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow_save(self: Store, data: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            saving.set()
            await release.wait()
        await original(self, data)

    async def move() -> None:
        async with windows.async_hold((XPAN_A,), 900):
            await asyncio.Event().wait()

    with patch.object(Store, "async_save", slow_save):
        task = asyncio.create_task(move())
        await saving.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert windows.seconds_left(XPAN_A) == 0
    assert hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY]["data"] == {}
