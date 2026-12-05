"""Serialisation of pending dataset writes to Thread border routers.

Shared by the integrations that write them: a write through one border router,
or another integration's, waits for the one under way.
"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

DATASET_LOCK_KEY: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_dataset_lock")
DATASET_CHANGES_KEY: HassKey[_DatasetChanges] = HassKey(f"{DOMAIN}_dataset_changes")


@callback
def async_get_dataset_lock(hass: HomeAssistant) -> asyncio.Lock:
    """Return the lock serializing dataset writes across all border routers.

    Callers hold it across their read and write.
    """
    if (lock := hass.data.get(DATASET_LOCK_KEY)) is None:
        lock = hass.data[DATASET_LOCK_KEY] = asyncio.Lock()
    return lock


class _DatasetChanges:
    """The dataset changes under way, which stopping Home Assistant waits for."""

    def __init__(self) -> None:
        self.running: set[asyncio.Task[Any]] = set()
        self.stopping = False

    async def async_drain(self) -> None:
        # A change starting from here would be waited for by no shutdown job.
        self.stopping = True
        if self.running:
            await asyncio.wait(self.running)


@callback
def async_setup_dataset_changes(hass: HomeAssistant) -> None:
    """Have stopping Home Assistant wait for the dataset changes under way.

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

    In a task of its own, which callers such as websocket commands await
    shielded, so cancelling them leaves it running. Stopping Home Assistant
    waits for it at most for its shutdown stage, 20 s, and refuses one asked
    for from then on. The change takes the dataset lock itself.
    """
    changes = _dataset_changes(hass)
    if changes.stopping:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="stopping")
    task = hass.async_create_task(change(), "thread dataset change", eager_start=True)
    if not task.done():
        changes.running.add(task)
        task.add_done_callback(changes.running.discard)
    return await asyncio.shield(task)
