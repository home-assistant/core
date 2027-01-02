"""Test Thread dataset changes are made one at a time and run to their end."""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import AsyncMock

import pytest

from homeassistant.components.thread import (
    ThreadBorderRouter,
    async_add_dataset,
    async_change_channel,
    async_create_network,
    async_get_dataset_changes,
    async_merge_network,
    async_rotate_network_key,
    async_set_network,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.components.thread.dataset_change import dataset_change
from homeassistant.components.thread.dataset_store import async_get_store
from homeassistant.core import CoreState, HassJob, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from . import DATASET_1, TEST_BORDER_AGENT_ID


class HeldChange:
    """A dataset change which stays under way until it is released."""

    def __init__(self) -> None:
        """Initialize the change."""
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.done = False

    async def async_run(self, hass: HomeAssistant) -> None:
        """Run the change."""
        await self._async_change(hass, self)

    @staticmethod
    @dataset_change
    async def _async_change(hass: HomeAssistant, change: HeldChange) -> None:
        change.started.set()
        await change.release.wait()
        change.done = True


async def _async_yield() -> None:
    """Let tasks run which wait for nothing but the event loop."""
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda hass, router, _: async_create_network(hass, "test", router),
            id="create_network",
        ),
        pytest.param(async_set_network, id="set_network"),
        pytest.param(
            lambda hass, router, _: async_change_channel(hass, router, 20, 300000),
            id="change_channel",
        ),
        pytest.param(
            lambda hass, router, dataset_id: async_merge_network(
                hass, router, dataset_id, 28800000
            ),
            id="merge_network",
        ),
        pytest.param(
            lambda hass, router, _: async_rotate_network_key(hass, router, 28800000),
            id="rotate_network_key",
        ),
    ],
)
async def test_change_waits_for_the_one_under_way(
    hass: HomeAssistant,
    change: Callable[
        [HomeAssistant, ThreadBorderRouter, str], Coroutine[Any, Any, None]
    ],
) -> None:
    """Test a border router is not even read while another one is changed."""
    await async_add_dataset(hass, "test", DATASET_1)
    dataset_id = next(iter((await async_get_store(hass)).datasets))
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_border_agent_id.return_value = TEST_BORDER_AGENT_ID
    border_router.async_get_active_dataset_tlvs.side_effect = HomeAssistantError("read")
    held = HeldChange()
    first = asyncio.create_task(held.async_run(hass))
    await held.started.wait()

    second = asyncio.create_task(change(hass, border_router, dataset_id))
    await _async_yield()
    assert border_router.mock_calls == []

    held.release.set()
    await first
    with pytest.raises(HomeAssistantError, match="read"):
        await second


async def test_change_goes_on_if_its_caller_is_cancelled(hass: HomeAssistant) -> None:
    """Test a change is not cut short, and keeps others waiting to its end."""
    held = HeldChange()
    caller = asyncio.create_task(held.async_run(hass))
    await held.started.wait()

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    lock = async_get_dataset_changes(hass).lock
    assert lock.locked()

    held.release.set()
    async with lock:
        assert held.done


async def test_stopping_waits_for_a_change(hass: HomeAssistant) -> None:
    """Test stopping waits for the change under way and refuses a waiting one."""
    under_way = HeldChange()
    first = asyncio.create_task(under_way.async_run(hass))
    await under_way.started.wait()
    waiting = HeldChange()
    second = asyncio.create_task(waiting.async_run(hass))
    await _async_yield()

    stop = asyncio.create_task(hass.async_stop(force=True))
    await _async_yield()
    # Integrations are not stopped yet
    assert hass.state is CoreState.running

    under_way.release.set()
    await stop
    await first
    assert under_way.done
    with pytest.raises(HomeAssistantError) as exc_info:
        await second
    assert exc_info.value.translation_key == "stopping"
    assert not waiting.started.is_set()


async def test_change_is_refused_once_stopping(hass: HomeAssistant) -> None:
    """Test a change is refused as soon as the shutdown jobs run."""
    assert await async_setup_component(hass, DOMAIN, {})
    held = HeldChange()
    result: asyncio.Future[None] = hass.loop.create_future()

    async def async_ask() -> None:
        try:
            await held.async_run(hass)
        except HomeAssistantError as err:
            result.set_exception(err)

    hass.async_add_shutdown_job(HassJob(async_ask))
    await hass.async_stop(force=True)

    with pytest.raises(HomeAssistantError) as exc_info:
        await result
    assert exc_info.value.translation_key == "stopping"
    assert not held.started.is_set()
