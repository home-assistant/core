"""Thread dataset changes, made one at a time and run to their end."""

import asyncio
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.singleton import singleton
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN


class DatasetChanges:
    """What the dataset changes of all border routers share.

    The lock is held from the first read a change is based on to its last write.
    """

    def __init__(self) -> None:
        """Initialize the dataset changes."""
        self.lock = asyncio.Lock()
        self.stopping = False

    async def async_shutdown(self) -> None:
        """Have further changes refused and wait for the one under way."""
        self.stopping = True
        async with self.lock:
            pass


DATA_DATASET_CHANGES: HassKey[DatasetChanges] = HassKey("thread.dataset_changes")


@singleton(DATA_DATASET_CHANGES)
@callback
def async_get_dataset_changes(hass: HomeAssistant) -> DatasetChanges:
    """Return what the dataset changes of all border routers share."""
    changes = DatasetChanges()
    hass.async_add_shutdown_job(HassJob(changes.async_shutdown))
    return changes


def dataset_change[**_P, _R](
    func: Callable[Concatenate[HomeAssistant, _P], Coroutine[Any, Any, _R]],
) -> Callable[Concatenate[HomeAssistant, _P], Coroutine[Any, Any, _R]]:
    """Decorate a dataset change to run alone, and to its end if its caller is cancelled.

    Raises HomeAssistantError once Home Assistant is stopping.
    """

    @wraps(func)
    async def async_change(
        hass: HomeAssistant, *args: _P.args, **kwargs: _P.kwargs
    ) -> _R:
        changes = async_get_dataset_changes(hass)

        async def async_run() -> _R:
            async with changes.lock:
                if changes.stopping:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="stopping"
                    )
                return await func(hass, *args, **kwargs)

        # Stopping cancels websocket commands, which may be between two writes
        return await asyncio.shield(
            hass.async_create_task(async_run(), f"thread {func.__name__}")
        )

    return async_change
