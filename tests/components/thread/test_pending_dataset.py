"""Test the pending dataset bookkeeping shared by border router integrations."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.components.thread import (
    async_get_dataset_lock,
    async_get_propagation_windows,
)
from homeassistant.components.thread.pending_dataset import (
    LATE_TAKE_S,
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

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


@pytest.mark.parametrize(("in_flight", "left"), [(True, 300 + LATE_TAKE_S), (False, 0)])
async def test_failed_write(hass: HomeAssistant, in_flight: bool, left: int) -> None:
    """A failed write keeps its windows only while it may propagate."""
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
    assert windows.seconds_left(XPAN_A) == 300 + LATE_TAKE_S


async def test_the_write_timeout_covers_the_first_save(hass: HomeAssistant) -> None:
    """A save outlasting the write's timeout gives the write up before it starts."""
    windows = await async_get_propagation_windows(hass)
    written = False

    async def slow_save(data: Any) -> None:
        await asyncio.sleep(0.05)

    async def write() -> None:
        nonlocal written
        written = True

    with (
        patch(
            "homeassistant.components.thread.pending_dataset.Store.async_save",
            side_effect=slow_save,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await windows.async_write(
            (XPAN_A,), 300, write, write_timeout=0.01, in_flight=pytest.fail
        )

    assert exc_info.value.translation_key == "pending_dataset_write_timed_out"
    assert not written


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
