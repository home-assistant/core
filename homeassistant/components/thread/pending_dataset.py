"""Serialisation of pending dataset writes to Thread border routers.

Shared by the integrations that write them: a write through one border router,
or another integration's, waits for the one under way.
"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

DATASET_LOCK_KEY: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_dataset_lock")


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
    waits for it at most for its shutdown stage, 20 s. The change takes the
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
