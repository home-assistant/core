"""Support for restoring entity states on startup."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import math
from typing import Any, NamedTuple, Self, cast, override

from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
    EntityStateAttribute,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HomeAssistant,
    State,
    callback,
    valid_entity_id,
)
from homeassistant.exceptions import HomeAssistantError, UnsupportedStorageVersionError
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import json_loads

from . import entity_registry as er, start
from .entity import Entity
from .event import async_track_time_interval
from .json import JSONEncoder, cached_json_bytes, json_fragment
from .singleton import singleton
from .storage import Store

DATA_RESTORE_STATE: HassKey[RestoreStateData] = HassKey("restore_state")

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "core.restore_state"
STORAGE_VERSION = 1

# How long between periodically saving the current states to disk
STATE_DUMP_INTERVAL = timedelta(minutes=15)

# How long should a saved state be preserved if the entity no longer exists
STATE_EXPIRATION = timedelta(days=7)


class ExtraStoredData(ABC):
    """Object to hold extra stored data."""

    @abstractmethod
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data.

        Must be serializable by Home Assistant's JSONEncoder.
        """


class RestoredExtraData(ExtraStoredData):
    """Object to hold extra stored data loaded from storage."""

    def __init__(self, json_dict: dict[str, Any]) -> None:
        """Object to hold extra stored data."""
        self.json_dict = json_dict

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return self.json_dict


class StoredState:
    """Object to represent a stored state."""

    def __init__(
        self,
        state: State,
        extra_data: ExtraStoredData | None,
        last_seen: datetime,
        entity_registry_id: str | None = None,
    ) -> None:
        """Initialize a new stored state.

        entity_registry_id is the id of the entity registry entry of the entity
        which stored the state, or None if the entity has no registry entry.
        """
        self.entity_registry_id = entity_registry_id
        self.extra_data = extra_data
        self.last_seen = last_seen
        self.state = state

    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the stored state to be JSON serialized."""
        return {
            "state": self.state.json_fragment,
            "extra_data": self.extra_data.as_dict() if self.extra_data else None,
            "last_seen": self.last_seen,
            "entity_registry_id": self.entity_registry_id,
        }

    @classmethod
    def from_dict(cls, json_dict: dict) -> Self:
        """Initialize a stored state from a dict."""
        extra_data_dict = json_dict.get("extra_data")
        extra_data = RestoredExtraData(extra_data_dict) if extra_data_dict else None
        last_seen = json_dict["last_seen"]

        if isinstance(last_seen, str):
            last_seen = dt_util.parse_datetime(last_seen)

        return cls(
            cast(State, State.from_dict(json_dict["state"])),
            extra_data,
            last_seen,
            json_dict.get("entity_registry_id"),
        )


async def async_load(hass: HomeAssistant, *, load_empty: bool = False) -> None:
    """Load the restore state and the restore coordinator store."""
    data = async_get(hass)
    if load_empty:
        data.set_load_empty()
    await asyncio.gather(
        data.async_setup(),
        _async_get_restore_store_manager(hass).async_load(load_empty=load_empty),
    )


@callback
@singleton(DATA_RESTORE_STATE)
def async_get(hass: HomeAssistant) -> RestoreStateData:
    """Get the restore state data helper."""
    return RestoreStateData(hass)


class RestoreStateData:
    """Helper class for managing the helper saved data."""

    @classmethod
    async def async_save_persistent_states(cls, hass: HomeAssistant) -> None:
        """Dump states now."""
        await async_get(hass).async_dump_states()

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the restore state data class."""
        self.hass: HomeAssistant = hass
        self.store = Store[list[dict[str, Any]]](
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            encoder=JSONEncoder,
            owner=HOMEASSISTANT_DOMAIN,
        )
        # Stored states of entities without an entity registry entry, indexed
        # by entity_id
        self.last_states_by_entity_id: dict[str, StoredState] = {}
        # Stored states of entities with an entity registry entry, indexed by
        # entity registry id
        self.last_states_by_entity_registry_id: dict[str, StoredState] = {}
        self.entities: dict[str, RestoreEntity] = {}

    def set_load_empty(self) -> None:
        """Set the store to load empty and become read-only."""
        self.store.set_load_empty()

    async def async_setup(self) -> None:
        """Set up up the instance of this data helper."""
        await self.async_load()

        @callback
        def hass_start(hass: HomeAssistant) -> None:
            """Start the restore state task."""
            self.async_setup_dump()

        start.async_at_start(self.hass, hass_start)

        self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            self._async_entity_registry_entry_created,
            event_filter=_entity_registry_entry_created_filter,
        )

    @callback
    def _async_entity_registry_entry_created(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Index the state stored by entity_id by the new registry entry."""
        entity_id = event.data["entity_id"]
        if (stored_state := self.last_states_by_entity_id.get(entity_id)) is None:
            return
        registry_entry = er.async_get(self.hass).async_get(entity_id)
        assert registry_entry is not None
        # A recreated registry entry keeps its id and its own stored state
        if registry_entry.id in self.last_states_by_entity_registry_id:
            return
        del self.last_states_by_entity_id[entity_id]
        stored_state.entity_registry_id = registry_entry.id
        self.last_states_by_entity_registry_id[registry_entry.id] = stored_state

    async def async_load(self) -> None:
        """Load the instance of this data helper."""
        try:
            stored_states = await self.store.async_load()
        except UnsupportedStorageVersionError:
            raise
        except HomeAssistantError as exc:
            _LOGGER.error("Error loading last states", exc_info=exc)
            stored_states = None

        if stored_states is None:
            _LOGGER.debug("Not creating cache - no saved states found")
            stored_states = []
        await er.async_get(self.hass).async_wait_loaded()
        self._async_load_stored_states(stored_states)

    @callback
    def _async_load_stored_states(self, stored_states: list[dict[str, Any]]) -> None:
        """Replace the stored states with the serialized stored states."""
        entity_registry = er.async_get(self.hass)
        self.last_states_by_entity_id = {}
        self.last_states_by_entity_registry_id = {}
        for item in stored_states:
            if not valid_entity_id(entity_id := item["state"]["entity_id"]):
                continue
            stored_state = StoredState.from_dict(item)
            # Stored before states were indexed by entity registry id
            if (
                "entity_registry_id" not in item
                and (registry_entry := entity_registry.async_get(entity_id)) is not None
            ):
                stored_state.entity_registry_id = registry_entry.id
            if (entity_registry_id := stored_state.entity_registry_id) is not None:
                self.last_states_by_entity_registry_id[entity_registry_id] = (
                    stored_state
                )
            else:
                self.last_states_by_entity_id[entity_id] = stored_state
        _LOGGER.debug(
            "Created cache with %s and %s",
            list(self.last_states_by_entity_id),
            list(self.last_states_by_entity_registry_id),
        )

    @callback
    def async_get_stored_state(self, entity_id: str) -> StoredState | None:
        """Get the stored state of an entity, if any."""
        if (registry_entry := er.async_get(self.hass).async_get(entity_id)) is None:
            return self.last_states_by_entity_id.get(entity_id)
        stored_state = self.last_states_by_entity_registry_id.get(registry_entry.id)
        if (
            stored_state is not None
            and (state := stored_state.state).entity_id != entity_id
        ):
            # The entity_id was changed after the state was stored
            stored_state.state = State(
                entity_id,
                state.state,
                state.attributes,
                last_changed=state.last_changed,
                last_reported=state.last_reported,
                last_updated=state.last_updated,
                context=state.context,
                validate_entity_id=False,
            )
        return stored_state

    @callback
    def async_get_stored_states(self) -> list[StoredState]:
        """Get the set of states which should be stored.

        This includes the states of all registered entities, as well as the
        stored states from the previous run, which have not been created as
        entities on this run, and have not expired.
        """
        now = dt_util.utcnow()
        all_states = self.hass.states.async_all()
        # Entities currently backed by an entity object
        current_states_by_entity_id = {
            state.entity_id: state
            for state in all_states
            if not state.attributes.get(EntityStateAttribute.RESTORED)
        }

        # Start with the currently registered states
        stored_states: list[StoredState] = []
        current_entity_registry_ids: set[str] = set()
        for entity_id, entity in self.entities.items():
            if entity_id not in current_states_by_entity_id:
                continue
            entity_registry_id = (
                registry_entry.id
                if (registry_entry := entity.registry_entry) is not None
                else None
            )
            if entity_registry_id is not None:
                current_entity_registry_ids.add(entity_registry_id)
            try:
                extra_data = entity.extra_restore_state_data
            except Exception:
                _LOGGER.exception(
                    "Error getting extra restore state data for %s", entity_id
                )
                continue
            stored_states.append(
                StoredState(
                    current_states_by_entity_id[entity_id],
                    extra_data,
                    now,
                    entity_registry_id,
                )
            )
        expiration_time = now - STATE_EXPIRATION

        for (
            entity_registry_id,
            stored_state,
        ) in self.last_states_by_entity_registry_id.items():
            # Don't save old states that have entities in the current run
            if entity_registry_id in current_entity_registry_ids:
                continue

            # Don't save old states that have expired
            if stored_state.last_seen < expiration_time:
                continue

            stored_states.append(stored_state)

        for entity_id, stored_state in self.last_states_by_entity_id.items():
            # Don't save old states that have entities in the current run
            # They are either registered and already part of stored_states,
            # or no longer care about restoring.
            if entity_id in current_states_by_entity_id:
                continue

            # Don't save old states that have expired
            if stored_state.last_seen < expiration_time:
                continue

            stored_states.append(stored_state)

        return stored_states

    async def async_dump_states(self) -> None:
        """Save the current state machine to storage."""
        _LOGGER.debug("Dumping states")
        try:
            await self.store.async_save(
                [
                    stored_state.as_dict()
                    for stored_state in self.async_get_stored_states()
                ]
            )
        except HomeAssistantError as exc:
            _LOGGER.error("Error saving current states", exc_info=exc)
        except Exception:
            _LOGGER.exception("Unexpected error saving current states")

    @callback
    def async_setup_dump(self, *args: Any) -> None:
        """Set up the restore state listeners."""

        async def _async_dump_states(*_: Any) -> None:
            await self.async_dump_states()

        # Dump the initial states now. This helps minimize the risk of having
        # old states loaded by overwriting the last states once Home Assistant
        # has started and the old states have been read.
        self.hass.async_create_task_internal(
            _async_dump_states(), "RestoreStateData dump"
        )

        # Dump states periodically
        cancel_interval = async_track_time_interval(
            self.hass,
            _async_dump_states,
            STATE_DUMP_INTERVAL,
            name="RestoreStateData dump states",
        )

        async def _async_dump_states_at_stop(*_: Any) -> None:
            cancel_interval()
            await self.async_dump_states()

        # Dump states when stopping hass
        self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _async_dump_states_at_stop
        )

    @callback
    def async_restore_entity_added(self, entity: RestoreEntity) -> None:
        """Store this entity's state when hass is shutdown."""
        self.entities[entity.entity_id] = entity

    @callback
    def async_restore_entity_removed(
        self,
        entity_id: str,
        state: State | None,
        extra_data: ExtraStoredData | None,
        entity_registry_id: str | None = None,
    ) -> None:
        """Unregister this entity from saving state."""
        # When an entity is being removed from hass, store its last state. This
        # allows us to support state restoration if the entity is removed, then
        # re-added while hass is still running.
        # To fully mimic all the attribute data types when loaded from storage,
        # we're going to serialize it to JSON and then re-load it.
        if state is not None:
            state = State.from_dict(json_loads(state.as_dict_json))  # type: ignore[arg-type]
        if state is not None:
            stored_state = StoredState(
                state, extra_data, dt_util.utcnow(), entity_registry_id
            )
            if entity_registry_id is None:
                self.last_states_by_entity_id[entity_id] = stored_state
            else:
                self.last_states_by_entity_registry_id[entity_registry_id] = (
                    stored_state
                )

        del self.entities[entity_id]

    @callback
    def async_restore_entity_moved(
        self, entity: RestoreEntity, old_entity_id: str
    ) -> None:
        """Track an entity whose entity_id was changed in place."""
        # When removed and re-added, it is already tracked under its new
        # entity_id, this is backwards compatibility for custom integrations
        # not yet migrated to async_entity_id_changed, can be removed in
        # Home Assistant Core 2027.11.
        if self.entities.get(old_entity_id) is entity:
            del self.entities[old_entity_id]
            self.entities[entity.entity_id] = entity


@callback
def _entity_registry_entry_created_filter(
    event_data: er.EventEntityRegistryUpdatedData,
) -> bool:
    """Filter entity registry entry creations."""
    return event_data["action"] == "create"


class RestoreEntity(Entity):
    """Mixin class for restoring previous entity state."""

    # registry_entry is cleared before the entity is removed from the registry
    __added_entity_registry_id: str | None = None

    @override
    async def async_internal_added_to_hass(self) -> None:
        """Register this entity as a restorable entity."""
        await super().async_internal_added_to_hass()
        self.__added_entity_registry_id = (
            registry_entry.id
            if (registry_entry := self.registry_entry) is not None
            else None
        )
        async_get(self.hass).async_restore_entity_added(self)

    @override
    async def async_internal_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        try:
            extra_data = self.extra_restore_state_data
        except Exception:
            _LOGGER.exception(
                "Error getting extra restore state data for %s", self.entity_id
            )
            state = None
            extra_data = None
        else:
            state = self.hass.states.get(self.entity_id)
        async_get(self.hass).async_restore_entity_removed(
            self.entity_id, state, extra_data, self.__added_entity_registry_id
        )
        await super().async_internal_will_remove_from_hass()

    @callback
    @override
    def async_internal_entity_id_changed(self, old_entity_id: str) -> None:
        """Track restore state under the new entity_id."""
        super().async_internal_entity_id_changed(old_entity_id)
        async_get(self.hass).async_restore_entity_moved(self, old_entity_id)

    @callback
    def _async_get_restored_data(self) -> StoredState | None:
        """Get data stored for an entity, if any."""
        if self.hass is None or self.entity_id is None:
            # Return None if this entity isn't added to hass yet
            _LOGGER.warning(  # type: ignore[unreachable]
                "Cannot get last state. Entity not added to hass"
            )
            return None
        return async_get(self.hass).async_get_stored_state(self.entity_id)

    async def async_get_last_state(self) -> State | None:
        """Get the entity state from the previous run."""
        if (stored_state := self._async_get_restored_data()) is None:
            return None
        return stored_state.state

    async def async_get_last_extra_data(self) -> ExtraStoredData | None:
        """Get the entity specific state data from the previous run."""
        if (stored_state := self._async_get_restored_data()) is None:
            return None
        return stored_state.extra_data

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """Return entity specific state data to be restored.

        Implemented by platform classes.
        """
        return None


RESTORE_STORAGE_KEY = "core.restore_state_update_coordinator"
RESTORE_STORAGE_VERSION = 1
RESTORE_SCOPE_CONFIG_ENTRIES = "config_entries"
RESTORE_SCOPE_DOMAINS = "domains"

# How often the last seen time of data owned by a live coordinator is refreshed
RESTORE_LAST_SEEN_REFRESH = timedelta(days=1)

type RestoreScope = tuple[str, str]
type _StoreKey = tuple[RestoreScope, str]


class _StoredData(NamedTuple):
    """Data of a coordinator, JSON encoded, with the version it was stored under.

    last_seen is the timestamp a live coordinator last owned the data.
    """

    version: int
    data: bytes
    last_seen: float


@dataclass(slots=True)
class _Registration:
    """A live coordinator owning a storage key."""

    owner: object
    version: int
    data_func: Callable[[], Any]
    serialize_failed: bool = False


def _check_json_types(data: Any) -> None:
    """Raise TypeError unless data is restored unchanged from JSON.

    Our JSON encoder silently converts many types, e.g. tuples, datetimes,
    dataclasses and non-string keys, which then restore as a different type.
    """
    data_type = type(data)
    if data is None or data_type in (str, int, bool):
        return
    if data_type is float:
        if not math.isfinite(data):
            raise TypeError(f"{data!r} is not a finite float")
        return
    if data_type is list:
        for item in data:
            _check_json_types(item)
        return
    if data_type is dict:
        for key, value in data.items():
            if type(key) is not str:
                raise TypeError(f"Key {key!r} is not a str")
            _check_json_types(value)
        return
    raise TypeError(f"{data!r} is not a JSON type")


class _RestoreStoreManager:
    """Manage the single store holding the data of all restore coordinators.

    The store keeps config entry and domain scopes in separate top-level buckets,
    each mapping a config entry id or domain to a map of storage key to the
    version and data of a coordinator.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the store manager."""
        self._hass = hass
        # Saves are handed a fresh snapshot of immutable JSON fragments
        self._store: Store[dict[str, dict[str, dict[str, dict[str, Any]]]]] = Store(
            hass,
            RESTORE_STORAGE_VERSION,
            RESTORE_STORAGE_KEY,
            serialize_in_event_loop=False,
            owner=HOMEASSISTANT_DOMAIN,
        )
        self._data: dict[str, dict[str, dict[str, _StoredData]]] = {
            RESTORE_SCOPE_CONFIG_ENTRIES: {},
            RESTORE_SCOPE_DOMAINS: {},
        }
        self._registrations: dict[_StoreKey, _Registration] = {}
        # Coordinators whose data changed since it was last serialized
        self._dirty: set[_StoreKey] = set()
        # Whether _data differs from what was last saved
        self._changed = False
        # Whether the store exists on disk or a write to it was attempted
        self._store_written = False

    async def async_load(self, *, load_empty: bool = False) -> None:
        """Load the store and set up saving it.

        Optionally set the store to load empty and become read-only.
        """
        if load_empty:
            self._store.set_load_empty()
        try:
            stored = await self._store.async_load()
        except UnsupportedStorageVersionError:
            raise
        except HomeAssistantError as exc:
            _LOGGER.error("Error loading restore coordinator data", exc_info=exc)
            stored = None
        if stored is not None:
            self._store_written = True
            self._data = {
                bucket: {
                    scope_id: {
                        storage_key: _StoredData(
                            item["version"],
                            cached_json_bytes(item["data"]),
                            item["last_seen"],
                        )
                        for storage_key, item in scope_data.items()
                    }
                    for scope_id, scope_data in scopes.items()
                }
                for bucket, scopes in stored.items()
            }

        cancel_interval = async_track_time_interval(
            self._hass,
            self.async_dump,
            STATE_DUMP_INTERVAL,
            name="Restore coordinator dump",
        )

        async def _async_dump_at_final_write(_: Event) -> None:
            cancel_interval()
            # Write even if unchanged, to retry a failed write, but never create
            # the store when no coordinator ever used it
            if self._store_written:
                self._changed = True
            await self.async_dump()

        # Final write rather than stop, so data updated while stopping is saved
        self._hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_FINAL_WRITE, _async_dump_at_final_write
        )

    @callback
    def async_register(
        self,
        owner: object,
        scope: RestoreScope,
        storage_key: str,
        version: int,
        data_func: Callable[[], Any],
    ) -> None:
        """Register a coordinator as the owner of a storage key.

        data_func returns the data to store, and is called when saving.
        Raises ValueError if another live coordinator already uses the same
        scope and storage_key.
        """
        key = (scope, storage_key)
        if key in self._registrations:
            raise ValueError(
                f"Storage key {storage_key!r} is already in use for {scope[1]!r}"
            )
        self._registrations[key] = _Registration(owner, version, data_func)

    @callback
    def async_unregister(
        self, owner: object, scope: RestoreScope, storage_key: str
    ) -> None:
        """Unregister a coordinator's storage key, freeing it for reuse."""
        if not self._is_owner(owner, scope, storage_key):
            return
        key = (scope, storage_key)
        # A coordinator replacing this one, e.g. on reload, restores the latest data
        if key in self._dirty:
            self._dirty.remove(key)
            self._async_serialize(key)
        del self._registrations[key]

    @callback
    def async_get(
        self, scope: RestoreScope, storage_key: str
    ) -> tuple[Any, int] | None:
        """Return the data and version stored for a coordinator, or None."""
        bucket, scope_id = scope
        if (stored := self._data[bucket].get(scope_id, {}).get(storage_key)) is None:
            return None
        return json_loads(stored.data), stored.version

    @callback
    def async_schedule_save(
        self, owner: object, scope: RestoreScope, storage_key: str
    ) -> None:
        """Schedule saving the data of a coordinator with the next dump."""
        if self._is_owner(owner, scope, storage_key):
            self._dirty.add((scope, storage_key))

    @callback
    def async_remove_data(
        self, owner: object, scope: RestoreScope, storage_key: str
    ) -> None:
        """Remove the data stored for a coordinator."""
        if not self._is_owner(owner, scope, storage_key):
            return
        self._dirty.discard((scope, storage_key))
        bucket, scope_id = scope
        scope_data = self._data[bucket].get(scope_id, {})
        if storage_key not in scope_data:
            return
        del scope_data[storage_key]
        if not scope_data:
            del self._data[bucket][scope_id]
        self._async_schedule_dump()

    @callback
    def async_clear_config_entry(self, entry_id: str) -> None:
        """Remove all data stored for a config entry and reject its later saves."""
        scope = (RESTORE_SCOPE_CONFIG_ENTRIES, entry_id)
        self._registrations = {
            key: registration
            for key, registration in self._registrations.items()
            if key[0] != scope
        }
        self._dirty = {key for key in self._dirty if key[0] != scope}
        if self._data[RESTORE_SCOPE_CONFIG_ENTRIES].pop(entry_id, None) is None:
            return
        self._async_schedule_dump()

    async def async_dump(self, *_: Any) -> None:
        """Save the data of the coordinators that changed since the last dump.

        Data no live coordinator owned for STATE_EXPIRATION is removed, as nothing
        else removes it for e.g. a removed YAML integration or a renamed key.
        """
        dirty = self._dirty
        self._dirty = set()
        for key in dirty:
            self._async_serialize(key)
        self._async_expire()
        if not self._changed:
            return
        self._changed = False
        self._store_written = True
        _LOGGER.debug("Dumping restore coordinator data")
        try:
            await self._store.async_save(self._data_to_save())
        except WriteError as err:
            # No caller waits for a dump, and the final write retries it
            _LOGGER.error("Error saving restore coordinator data: %s", err)

    def _is_owner(self, owner: object, scope: RestoreScope, storage_key: str) -> bool:
        """Return if the coordinator currently owns the storage key.

        A shut down coordinator, or one whose config entry was removed after a
        failed unload, no longer owns its key and must not touch the data.
        """
        registration = self._registrations.get((scope, storage_key))
        return registration is not None and registration.owner is owner

    @callback
    def _async_serialize(self, key: _StoreKey) -> None:
        """Serialize the data of a coordinator, keeping its last good data on error."""
        registration = self._registrations[key]
        (bucket, scope_id), storage_key = key
        try:
            data = registration.data_func()
            _check_json_types(data)
            encoded = cached_json_bytes(data)
        except Exception:
            # Log once until it succeeds, as a broken coordinator fails every dump
            if not registration.serialize_failed:
                registration.serialize_failed = True
                _LOGGER.exception(
                    "Error serializing restore coordinator data for %s in %s",
                    storage_key,
                    scope_id,
                )
            return
        registration.serialize_failed = False
        scope_data = self._data[bucket].setdefault(scope_id, {})
        stored = scope_data.get(storage_key)
        if (
            stored is None
            or stored.version != registration.version
            or stored.data != encoded
        ):
            scope_data[storage_key] = _StoredData(
                registration.version, encoded, dt_util.utcnow().timestamp()
            )
            self._changed = True

    @callback
    def _async_expire(self) -> None:
        """Refresh the last seen time of owned data and remove expired data."""
        now = dt_util.utcnow().timestamp()
        refresh_before = now - RESTORE_LAST_SEEN_REFRESH.total_seconds()
        expire_before = now - STATE_EXPIRATION.total_seconds()
        for bucket, scopes in self._data.items():
            for scope_id, scope_data in list(scopes.items()):
                for storage_key, stored in list(scope_data.items()):
                    if ((bucket, scope_id), storage_key) in self._registrations:
                        if stored.last_seen < refresh_before:
                            scope_data[storage_key] = stored._replace(last_seen=now)
                            self._changed = True
                    elif stored.last_seen < expire_before:
                        del scope_data[storage_key]
                        self._changed = True
                if not scope_data:
                    del scopes[scope_id]

    @callback
    def _async_schedule_dump(self) -> None:
        """Dump soon, so removed data does not outlive a crash."""
        self._changed = True
        self._hass.async_create_task_internal(
            self.async_dump(), "Restore coordinator dump"
        )

    @callback
    def _data_to_save(self) -> dict[str, dict[str, dict[str, dict[str, Any]]]]:
        """Return the data to save."""
        return {
            bucket: {
                scope_id: {
                    storage_key: {
                        "version": stored.version,
                        "data": json_fragment(stored.data),
                        "last_seen": stored.last_seen,
                    }
                    for storage_key, stored in scope_data.items()
                }
                for scope_id, scope_data in scopes.items()
            }
            for bucket, scopes in self._data.items()
        }


DATA_RESTORE_STORE: HassKey[_RestoreStoreManager] = HassKey(
    "restore_state_update_coordinator"
)


@callback
@singleton(DATA_RESTORE_STORE)
def _async_get_restore_store_manager(hass: HomeAssistant) -> _RestoreStoreManager:
    """Get the manager of the restore coordinator store."""
    return _RestoreStoreManager(hass)


@callback
def async_clear_config_entry(hass: HomeAssistant, entry_id: str) -> None:
    """Remove all restore coordinator data stored for a config entry.

    Called by the config entry manager when an entry is removed, so stored data is
    cleaned up even for entries that were never set up, e.g. disabled ones.
    """
    _async_get_restore_store_manager(hass).async_clear_config_entry(entry_id)
