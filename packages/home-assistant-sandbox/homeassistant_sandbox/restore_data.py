"""Restored entity states that survive a new worker process."""

import logging
from typing import Any, override

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, restore_state
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.restore_state import StoredState

_LOGGER = logging.getLogger(__name__)


class WorkerRestoreStateData(restore_state.RestoreStateData):
    """Match stored states by unique ID instead of by entity registry ID.

    Each worker starts with an empty registry, so registry IDs change. Entity IDs
    can also change when two entities have the same name.
    """

    @override
    @callback
    def _async_entity_registry_entry_created(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Give a new registry entry the state stored under its unique ID."""
        entry = er.async_get(self.hass).async_get(event.data["entity_id"])
        assert entry is not None
        stored_state = self.last_states_by_entity_registry_id.pop(
            _stable_id(entry), None
        )
        if stored_state is not None:
            stored_state.entity_registry_id = entry.id
            self.last_states_by_entity_registry_id[entry.id] = stored_state

    @override
    @callback
    def async_get_stored_states(self) -> list[StoredState]:
        """Get the states to store, with IDs that the next worker recognizes."""
        entities = er.async_get(self.hass).entities
        return [
            StoredState(
                item.state,
                item.extra_data,
                item.last_seen,
                # An entity that did not show up in this worker still has a stable ID.
                _stable_id(entry)
                if item.entity_registry_id is not None
                and (entry := entities.get_entry(item.entity_registry_id)) is not None
                else item.entity_registry_id,
            )
            for item in super().async_get_stored_states()
        ]

    @override
    @callback
    def async_setup_dump(self, *args: Any) -> None:
        """Store states periodically, so that a crash loses little.

        A graceful shutdown sends them with its reply instead.
        """

        async def dump(_now: Any) -> None:
            await self.async_dump_states()

        async_track_time_interval(
            self.hass,
            dump,
            restore_state.STATE_DUMP_INTERVAL,
            name="Sandbox restore state dump",
            cancel_on_shutdown=True,
        )


def _stable_id(entry: er.RegistryEntry) -> str:
    return f"{entry.domain}.{entry.platform}.{entry.unique_id}"


async def async_load(hass: HomeAssistant) -> None:
    """Load the states and coordinator data that the previous worker stored."""
    data = WorkerRestoreStateData(hass)
    hass.data[restore_state.DATA_RESTORE_STATE] = data
    try:
        await data.async_setup()
    except Exception:
        _LOGGER.exception("sandbox: failed to load core.restore_state")
    coordinators = restore_state._async_get_restore_store_manager(hass)  # noqa: SLF001
    try:
        await coordinators.async_load()
    except Exception:
        _LOGGER.exception("sandbox: failed to load restored coordinator data")
