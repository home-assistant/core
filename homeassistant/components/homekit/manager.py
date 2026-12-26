"""Share entities with Apple Home across bridges and accessories."""

import asyncio
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Generator,
    Iterable,
    Mapping,
)
from contextlib import contextmanager, suppress
from copy import deepcopy
from enum import StrEnum
import logging
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

import probatio

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
    OperationNotAllowed,
    UnknownEntry,
)
from homeassistant.const import (
    CONF_DEVICES,
    CONF_ENTITY_ID,
    CONF_IP_ADDRESS,
    CONF_NAME,
    EVENT_STATE_CHANGED,
    MATCH_ALL,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    split_entity_id,
    valid_entity_id,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
    FILTER_SCHEMA,
)
from homeassistant.helpers.event import (
    async_track_state_added_domain,
    async_track_state_removed_domain,
)
from homeassistant.helpers.start import async_at_started

from .accessories import RELOAD_ON_CHANGE_ATTRS
from .aidmanager import AccessoryAidStorage
from .const import (
    CONF_ADVERTISE_IP,
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    CONF_VIDEO_CODEC,
    DATA_MANAGER,
    DOMAIN,
    ERR_OPTION_CONFLICT,
    ERR_PAUSED,
    ERR_PREVIEW_OUTDATED,
    EXTRA_BRIDGE_NAMES,
    FIRST_BRIDGE_NAME,
    MANAGEMENT_AUTO,
    MANAGEMENT_MANUAL,
    MAX_DEVICES,
    SIGNAL_APPLE_HOME_UPDATED,
    SIGNAL_STATUS_CHANGED,
    STATUS_RUNNING,
    VIDEO_CODEC_COPY,
    Unmatched,
)
from .iidmanager import AccessoryIIDStorage
from .models import (
    ChangeNotApplied,
    EntryNotCreated,
    HomeKitConfigEntry,
    entry_config,
    entry_homekit_data,
    entry_is_accessory,
    loaded_entry_data,
    running_entry_data,
)
from .repairs import (
    async_create_new_bridge_issue,
    async_create_not_converted_issue,
    async_delete_bridge_issues,
    async_delete_new_bridge_issue,
    async_delete_not_converted_issue,
    async_update_bridge_issues,
    async_update_new_accessory_issues,
    async_update_option_conflict_issues,
)
from .rules import (
    LocationLookup,
    Preview,
    Rules,
    async_match_entity,
    async_match_state,
    async_merge_exceptions,
    async_preview_rules,
    async_rules_from_legacy_config,
    async_state_is_bridgeable,
    entry_is_hidden,
    legacy_filter_shares,
)
from .store import AppleHomeData, AppleHomeStore
from .takeover import async_preview_take_over, async_take_over
from .util import (
    entity_needs_accessory_mode,
    state_needs_accessory_mode,
    validate_entity_config,
)

if TYPE_CHECKING:
    from . import HomeKit

_LOGGER = logging.getLogger(__name__)

# Registry changes that can change what the rules share or what is suggested
_ENTITY_CHANGES_THAT_MATTER = frozenset(
    {
        "area_id",
        "device_class",
        "device_id",
        "disabled_by",
        "entity_category",
        "entity_id",
        "hidden_by",
        "labels",
        # A TV or camera that only now says what it is
        "original_device_class",
        "supported_features",
    }
)
_DEVICE_CHANGES_THAT_MATTER = frozenset({"area_id", "disabled_by", "labels"})

RECONCILE_COOLDOWN = 1
PAIRING_CODE_TIMEOUT = 10
# Seconds a burst of changes may take before the Apple Home page hears of it
NOTIFY_COOLDOWN = 0.2
# The only domains whose entities work best paired on their own
ACCESSORY_MODE_DOMAINS = (
    Platform.CAMERA,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.REMOTE,
)


class SuggestionReason(StrEnum):
    """Why Home Assistant suggests pairing an entity on its own."""

    NOT_SHARED = "not_shared"
    ON_BRIDGE = "on_bridge"


def accessory_entity_id(entry: HomeKitConfigEntry) -> str | None:
    """Return the entity an accessory entry pairs."""
    entity_ids = entry_config(entry).get(CONF_FILTER, {}).get(CONF_INCLUDE_ENTITIES)
    return entity_ids[0] if entity_ids else None


def accessory_is_pinned(entry: HomeKitConfigEntry) -> bool:
    """Return if an accessory's filter names just the one entity it pairs."""
    entity_filter = entry_config(entry).get(CONF_FILTER, {})
    # Excluding a domain or pattern makes it take entities it does not name
    return len(entity_filter.get(CONF_INCLUDE_ENTITIES, [])) == 1 and not any(
        values for key, values in entity_filter.items() if key != CONF_INCLUDE_ENTITIES
    )


@callback
def async_pin_legacy_accessory(hass: HomeAssistant, entry: HomeKitConfigEntry) -> None:
    """Store the entity a YAML accessory pairs, picked as it was at every start.

    That is the first state its filter takes, not the first entity it names.
    """
    config = entry_config(entry)
    entity_filter = FILTER_SCHEMA(config.get(CONF_FILTER, {}))
    ent_reg = er.async_get(hass)
    entity_id = next(
        (
            state.entity_id
            for state in hass.states.async_all()
            if legacy_filter_shares(
                entity_filter, state.entity_id, ent_reg.async_get(state.entity_id)
            )
        ),
        None,
    )
    if entity_id is None:
        _LOGGER.warning(
            "HomeKit accessory %s pairs no entity, nothing matches its filter: %s",
            entry.title,
            config.get(CONF_FILTER, {}),
        )
        return
    options = {
        **entry.options,
        CONF_FILTER: {
            CONF_INCLUDE_DOMAINS: [],
            CONF_INCLUDE_ENTITIES: [entity_id],
            CONF_EXCLUDE_DOMAINS: [],
            CONF_EXCLUDE_ENTITIES: [],
        },
    }
    # The accessory starts with it right away, so saved first to keep the
    # update listener from reloading it
    entry.runtime_data.saved_config = deepcopy({**entry.data, **options})
    hass.config_entries.async_update_entry(entry, options=options)
    hass.data[DATA_MANAGER].async_schedule_reconcile()


@callback
def _rules_take(
    rules: Rules, entity_id: str, state: State | None, lookup: LocationLookup
) -> bool:
    """Return if rules take an entity, whatever HomeKit supports of it now.

    What keeps an entity off must hold also while its state is missing or
    lacks what HomeKit needs, like a speaker that lost its features while
    unavailable.
    """
    if not async_match_entity(rules, entity_id, lookup):
        return False
    if rules.names_always(entity_id):
        return True
    # A TV, camera or lock is paired on its own instead
    if state is not None:
        return not state_needs_accessory_mode(state)
    return (entry := lookup.entry(entity_id)) is None or not (
        entity_needs_accessory_mode(entry)
    )


def _same_options(entity_id: str, first: Any, second: Any) -> bool:
    """Return if two sets of options of an entity work the same.

    YAML stored them with the defaults filled in, the options flow without.
    """
    if first == second:
        return True
    try:
        return validate_entity_config({entity_id: first}) == validate_entity_config(
            {entity_id: second}
        )
    except probatio.Invalid:
        return False


def _renamed_in_options(
    entity_config: dict[str, dict[str, Any]], old_entity_id: str, new_entity_id: str
) -> dict[str, dict[str, Any]]:
    """Return entity options with an entity renamed, also where it is linked."""
    return {
        new_entity_id if entity_id == old_entity_id else entity_id: {
            key: new_entity_id if value == old_entity_id else value
            for key, value in entity_options.items()
        }
        for entity_id, entity_options in entity_config.items()
    }


class AppleHomeManager:
    """Decide which bridge shares which entity, and keep the bridges in sync."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the manager."""
        self.hass = hass
        self._store = AppleHomeStore(hass)
        self._lock = asyncio.Lock()
        # Counts the changes, so listeners can share what they build per change
        self.revision = 0
        # The catalog counts entities by type and place, so only follows these
        self.catalog_revision = 0
        self._unsubs: list[CALLBACK_TYPE] = []
        # Parsed rules per bridge, valid as long as the entry options are
        self._rules_cache: dict[str, tuple[Mapping[str, Any], Rules]] = {}
        # Paired entities the rules of their bridge no longer share
        self.no_longer_matching: dict[str, set[str]] = {}
        # Entities whose bridges and accessory use different options, with them
        self.option_conflicts: dict[str, list[str]] = {}
        # Entities the rules share, but that do not fit on a bridge
        self.waiting: dict[str | None, set[str]] = {}
        # Entities whose state appeared since the last reconcile
        self._added_states: set[str] = set()
        # Set for the first reconcile once Home Assistant has started
        self._prune_missing = False
        # Set once legacy bridges are converted, which they wait for to start
        self._converted = asyncio.Event()
        # What a bridge waits for to start: converting it
        self._pending: dict[str, set[asyncio.Task[None]]] = {}
        # The IDs of each bridge and accessory, loaded once
        self._aid_storages: dict[str, asyncio.Task[AccessoryAidStorage]] = {}
        self._iid_storages: dict[str, asyncio.Task[AccessoryIIDStorage]] = {}
        # Renames that came while the accessory IDs of a bridge loaded
        self._aid_renames: dict[str, list[tuple[str, str]]] = {}
        # Legacy bridges that failed to convert, which do not start
        self._not_converted: set[str] = set()
        # Bridges that may have lost their entities with the store
        self._lost: set[str] = set()
        # Entities removed from the registry since the last reconcile
        self._removed_entities: set[str] = set()
        # One standalone accessory per entity, also for requests at once
        self._entity_locks: WeakValueDictionary[str, asyncio.Lock] = (
            WeakValueDictionary()
        )
        # Bridges a deleted button or doorbell left since the last reconcile
        self._push_pending: set[str] = set()
        self._pause_lock = asyncio.Lock()
        # Entries to set up again after pausing or resuming
        self._pause_pending: set[str] = set()
        self._debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=RECONCILE_COOLDOWN,
            immediate=False,
            function=self.async_reconcile,
        )
        self._notify_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=NOTIFY_COOLDOWN,
            immediate=False,
            function=self._async_send_update,
        )

    @property
    def data(self) -> AppleHomeData:
        """Return the Apple Home data."""
        return self._store.data

    async def async_setup(self) -> None:
        """Load the data, take stock of the bridges and follow changes."""
        await self._store.async_load()
        hass = self.hass
        data = self.data
        bridges = sorted(self._bridge_entries(), key=lambda entry: entry.created_at)
        new_bridges = [entry for entry in bridges if entry.entry_id not in data.bridges]
        self._async_take_bridges(bridges)
        if not self._store.loaded_from_disk:
            # Without the data, bridges with rules lost it, unless they are new
            self._lost = {
                entry.entry_id for entry in bridges if CONF_RULES in entry.options
            }
        # Existing setups keep their bridges as they are, also ones that come
        # back next to Apple Home, like from a backup; one Home Assistant
        # took over already, and could not convert yet, does not undo that
        if data.management == MANAGEMENT_AUTO and any(
            CONF_RULES not in entry.options for entry in new_bridges
        ):
            self._async_manage_manually()
        await self._async_take_entity_configs(
            # Every entry pairing an entity, as setups from before can have
            # more than one
            [
                *(
                    entry
                    for entry in self.hass.config_entries.async_entries(
                        DOMAIN, include_ignore=False
                    )
                    if entry_is_accessory(entry)
                ),
                *bridges,
            ],
            # Before Apple Home, an entry without options used the defaults
            with_defaults=not self._store.loaded_from_disk,
        )

        @callback
        def _schedule(_event: Event[Any]) -> None:
            self.catalog_revision += 1
            self.async_schedule_reconcile()

        @callback
        def _state_added(event: Event[EventStateChangedData]) -> None:
            entity_id = event.data["entity_id"]
            self._added_states.add(entity_id)
            _schedule(event)

        @callback
        def _entity_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
            if event.data["action"] == "remove":
                self._removed_entities.add(event.data["entity_id"])
            elif event.data["action"] == "update" and (
                old_entity_id := event.data.get("old_entity_id")
            ):
                self._async_entity_renamed(old_entity_id, event.data["entity_id"])
            _schedule(event)

        @callback
        def _entity_matters(event_data: er.EventEntityRegistryUpdatedData) -> bool:
            return event_data[
                "action"
            ] != "update" or not _ENTITY_CHANGES_THAT_MATTER.isdisjoint(
                event_data["changes"]
            )

        @callback
        def _device_matters(event_data: dr.EventDeviceRegistryUpdatedData) -> bool:
            if event_data["action"] == "update":
                return not _DEVICE_CHANGES_THAT_MATTER.isdisjoint(event_data["changes"])
            return event_data["action"] == "remove"

        @callback
        def _device_updated(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
            if event.data["action"] == "remove":
                device_id = event.data["device_id"]
                self._push_pending.update(
                    entry.entry_id
                    for entry in self._bridge_entries()
                    if device_id in entry_config(entry).get(CONF_DEVICES, [])
                )
            _schedule(event)

        @callback
        def _support_may_change(event_data: EventStateChangedData) -> bool:
            # What HomeKit supports of an entity, as its accessories reload on
            old_state = event_data["old_state"]
            new_state = event_data["new_state"]
            return (
                old_state is not None
                and new_state is not None
                and any(
                    old_state.attributes.get(attr) != new_state.attributes.get(attr)
                    for attr in RELOAD_ON_CHANGE_ATTRS
                )
            )

        # Removing a floor updates its areas, so area events cover floors
        @callback
        def _area_matters(event_data: ar.EventAreaRegistryUpdatedData) -> bool:
            return event_data["action"] in ("update", "remove")

        self._unsubs = [
            async_track_state_added_domain(hass, MATCH_ALL, _state_added),
            async_track_state_removed_domain(hass, MATCH_ALL, _schedule),
            hass.bus.async_listen(
                EVENT_STATE_CHANGED, _schedule, event_filter=_support_may_change
            ),
            hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                _entity_updated,
                event_filter=_entity_matters,
            ),
            hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED,
                _device_updated,
                event_filter=_device_matters,
            ),
            hass.bus.async_listen(
                ar.EVENT_AREA_REGISTRY_UPDATED, _schedule, event_filter=_area_matters
            ),
            async_dispatcher_connect(
                hass, SIGNAL_STATUS_CHANGED, self._async_status_changed
            ),
            async_dispatcher_connect(
                hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._async_entry_changed
            ),
        ]
        async_at_started(hass, self._async_started)

    @callback
    def _async_entity_renamed(self, old_entity_id: str, new_entity_id: str) -> None:
        """Keep a renamed entity on its bridge, with its exceptions.

        Its accessory keeps its ID, so the Apple Home app sees no change.
        """
        data = self.data
        data.rules = data.rules.with_renamed(old_entity_id, new_entity_id)
        for entry_id, entities in data.bridges.items():
            if old_entity_id in entities:
                entities[entities.index(old_entity_id)] = new_entity_id
            rules = self.bridge_rules(entry_id)
            if (renamed := rules.with_renamed(old_entity_id, new_entity_id)) != rules:
                self._async_write_bridge_rules(entry_id, renamed)
            # Bridged before it had a unique ID, its aid is kept by entity ID
            self._async_rename_aid(entry_id, old_entity_id, new_entity_id)
        for suggestions in (data.dismissed_suggestions, data.known_suggestions):
            if suggestions is not None and old_entity_id in suggestions:
                suggestions.discard(old_entity_id)
                suggestions.add(new_entity_id)
        if old_entity_id in data.new_accessories:
            data.new_accessories[data.new_accessories.index(old_entity_id)] = (
                new_entity_id
            )
            # Reconcile raises it again under the new name
            async_update_new_accessory_issues(self.hass, [], [old_entity_id])
        for entry in self.accessory_entries_of(old_entity_id):
            self.hass.config_entries.async_update_entry(
                entry,
                options={
                    **entry.options,
                    CONF_FILTER: {
                        **entry_config(entry).get(CONF_FILTER, {}),
                        CONF_INCLUDE_ENTITIES: [new_entity_id],
                    },
                },
            )
        # Its own options, and where other entities link to it as a sensor
        entity_config = _renamed_in_options(
            data.entity_config, old_entity_id, new_entity_id
        )
        overrides = {
            entry_id: _renamed_in_options(options, old_entity_id, new_entity_id)
            for entry_id, options in data.entity_config_overrides.items()
        }
        if (entity_config, overrides) != (
            data.entity_config,
            data.entity_config_overrides,
        ):
            data.entity_config = entity_config
            data.entity_config_overrides = overrides
            self.hass.async_create_task(self.async_push_entity_config())
        self._store.async_schedule_save()

    @callback
    def _aid_storage_task(self, entry_id: str) -> asyncio.Task[AccessoryAidStorage]:
        task = self._aid_storages.get(entry_id)
        # One that failed to load tries again
        if task is None or (task.done() and (task.cancelled() or task.exception())):
            task = self._aid_storages[entry_id] = self.hass.async_create_task(
                self._async_load_aids(entry_id), f"homekit aids {entry_id}"
            )
        return task

    async def _async_load_aids(self, entry_id: str) -> AccessoryAidStorage:
        aid_storage = AccessoryAidStorage(self.hass, entry_id)
        await aid_storage.async_initialize()
        # Before any user gets it, so none sees an old entity ID
        renamed = False
        for old_entity_id, new_entity_id in self._aid_renames.pop(entry_id, []):
            renamed |= aid_storage.async_rename_entity_id(old_entity_id, new_entity_id)
        if renamed:
            aid_storage.async_schedule_save()
        return aid_storage

    async def async_aid_storage(self, entry_id: str) -> AccessoryAidStorage:
        """Return the accessory IDs of a bridge or accessory.

        Everything uses this one copy, so none saves over another.
        """
        return await asyncio.shield(self._aid_storage_task(entry_id))

    async def async_iid_storage(self, entry_id: str) -> AccessoryIIDStorage:
        """Return the IDs of the services of a bridge or accessory, one copy too."""
        task = self._iid_storages.get(entry_id)
        if task is None or (task.done() and (task.cancelled() or task.exception())):
            task = self._iid_storages[entry_id] = self.hass.async_create_task(
                self._async_load_iids(entry_id), f"homekit iids {entry_id}"
            )
        return await asyncio.shield(task)

    async def _async_load_iids(self, entry_id: str) -> AccessoryIIDStorage:
        iid_storage = AccessoryIIDStorage(self.hass, entry_id)
        await iid_storage.async_initialize()
        return iid_storage

    @callback
    def _async_rename_aid(
        self, entry_id: str, old_entity_id: str, new_entity_id: str
    ) -> None:
        """Rename an entity in the accessory IDs of a bridge, loaded or not."""
        task = self._aid_storage_task(entry_id)
        if not task.done() or task.cancelled() or task.exception():
            self._aid_renames.setdefault(entry_id, []).append(
                (old_entity_id, new_entity_id)
            )
            return
        aid_storage = task.result()
        if aid_storage.async_rename_entity_id(old_entity_id, new_entity_id):
            aid_storage.async_schedule_save()

    async def async_forget_storages(self, entry_id: str) -> None:
        """Drop the IDs of a removed entry, so no later save writes them again."""
        self._aid_renames.pop(entry_id, None)
        for tasks in (self._aid_storages, self._iid_storages):
            if (task := tasks.pop(entry_id, None)) is None:
                continue
            if not task.done():
                task.cancel()
            elif not task.cancelled() and not task.exception():
                if (store := task.result().store) is not None:
                    await store.async_remove()

    async def async_save(self) -> None:
        """Save Apple Home's data now."""
        await self._store.async_save()

    @property
    def lock(self) -> asyncio.Lock:
        """Return the lock that keeps changes to the bridges apart."""
        return self._lock

    @callback
    def _async_track(self, entry_id: str, target: Coroutine[Any, Any, None]) -> None:
        """Run work a bridge waits for before it starts."""
        task = self.hass.async_create_task(target)
        tasks = self._pending.setdefault(entry_id, set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def async_take_entity_config(
        self, entry: HomeKitConfigEntry, *, replace: bool = False
    ) -> bool:
        """Keep the entity options an entry has, as YAML and the options flow add them.

        Replace when they are all of them, as the options flow saves, which
        starts from the ones the entry uses: what it changed is shared, and
        options the entry keeps of its own stay where it left them. Returns
        whether it had any.
        """
        if CONF_ENTITY_CONFIG not in entry.data | entry.options:
            return False
        if not replace:
            await self._async_take_entity_configs([entry], with_defaults=False)
            return True
        before = self.entity_config_for(entry.entry_id)
        after = entry_config(entry)[CONF_ENTITY_CONFIG]
        shared = self.data.entity_config
        overrides = self.data.entity_config_overrides.get(entry.entry_id, {})
        for entity_id in before.keys() | after.keys():
            if before.get(entity_id) == after.get(entity_id):
                continue
            if entity_id in after:
                shared[entity_id] = after[entity_id]
            else:
                shared.pop(entity_id, None)
            overrides.pop(entity_id, None)
        await self._async_drop_entity_config([entry])
        return True

    async def _async_take_entity_configs(
        self, entries: list[HomeKitConfigEntry], *, with_defaults: bool
    ) -> None:
        """Keep the entity options entries had of their own before Apple Home.

        The first entry's options of an entity are shared, and an entry with
        other ones keeps them, so nothing changes in the Apple Home app until
        the user picks one set in a repair. With defaults, an entry without
        options counts as one using the defaults. One shared already by
        another entry keeps the shared options, which may be the defaults.
        """
        configs = {
            entry.entry_id: entry_config(entry).get(CONF_ENTITY_CONFIG, {})
            for entry in entries
            if with_defaults or CONF_ENTITY_CONFIG in entry.data | entry.options
        }
        shared = self.data.entity_config
        overrides = self.data.entity_config_overrides
        for entity_id in {
            entity_id for config in configs.values() for entity_id in config
        }:
            if entity_id not in shared and any(
                entry_id not in configs for entry_id in self._shared_by(entity_id)
            ):
                options: dict[str, Any] = {}
            else:
                options = shared.setdefault(
                    entity_id,
                    next(
                        config[entity_id]
                        for config in configs.values()
                        if entity_id in config
                    ),
                )
            for entry_id, config in configs.items():
                if not _same_options(entity_id, config.get(entity_id, {}), options):
                    overrides.setdefault(entry_id, {})[entity_id] = config.get(
                        entity_id, {}
                    )
        await self._async_drop_entity_config(
            [
                entry
                for entry in entries
                if CONF_ENTITY_CONFIG in entry.data | entry.options
            ]
        )

    async def _async_drop_entity_config(
        self, entries: list[HomeKitConfigEntry]
    ) -> None:
        """Remove the entity options from entries, once the store has them."""
        if not entries:
            return
        # Saved before they leave the entries, so they are never only in memory
        await self._store.async_save()
        for entry in entries:
            self.hass.config_entries.async_update_entry(
                entry,
                data={k: v for k, v in entry.data.items() if k != CONF_ENTITY_CONFIG},
                options={
                    k: v for k, v in entry.options.items() if k != CONF_ENTITY_CONFIG
                },
            )

    def entity_config_for(self, entry_id: str) -> dict[str, dict[str, Any]]:
        """Return the entity options a bridge or accessory uses."""
        return deepcopy(
            {
                **self.data.entity_config,
                **self.data.entity_config_overrides.get(entry_id, {}),
            }
        )

    def entity_options(self, entry_id: str, entity_id: str) -> dict[str, Any]:
        """Return the options a bridge or accessory uses for an entity, to read."""
        overrides = self.data.entity_config_overrides.get(entry_id, {})
        if entity_id in overrides:
            return overrides[entity_id]
        return self.data.entity_config.get(entity_id, {})

    def _shared_by(self, entity_id: str) -> list[str]:
        """Return the bridges and accessory sharing an entity."""
        # Setups from before Apple Home can pair one more than once
        return [
            *self.bridges_sharing(entity_id),
            *(entry.entry_id for entry in self.accessory_entries_of(entity_id)),
        ]

    @callback
    def _async_settle_option_conflicts(self) -> None:
        """Drop the options entries kept of their own that no longer differ.

        What is left are entities whose bridges and accessory use different
        options, which a repair asks about.
        """
        data = self.data
        overrides = data.entity_config_overrides
        conflicts: dict[str, list[str]] = {}
        changed = False
        for entity_id in {e for own in overrides.values() for e in own}:
            sharing = self._shared_by(entity_id)
            # Not loaded yet, or its bridge is not converted yet: kept until
            # something shares it again
            if not sharing:
                continue
            used = [self.entity_options(entry_id, entity_id) for entry_id in sharing]
            if any(
                not _same_options(entity_id, options, used[0]) for options in used[1:]
            ):
                conflicts[entity_id] = sharing
                # Ones not sharing it any more do not take part
                for entry_id, own in overrides.items():
                    if entry_id not in sharing and entity_id in own:
                        del own[entity_id]
                        changed = True
                continue
            # The ones sharing it agree, so theirs are the options
            if used[0]:
                data.entity_config[entity_id] = used[0]
            else:
                data.entity_config.pop(entity_id, None)
            for own in overrides.values():
                own.pop(entity_id, None)
            changed = True
        data.entity_config_overrides = {
            entry_id: options for entry_id, options in overrides.items() if options
        }
        self.option_conflicts = conflicts
        if changed:
            self._store.async_schedule_save()
            self.hass.async_create_task(self.async_push_entity_config())

    async def async_resolve_option_conflict(
        self, entity_id: str, entry_id: str
    ) -> None:
        """Use the options a bridge or accessory has of an entity everywhere."""
        data = self.data
        options = self.entity_options(entry_id, entity_id)
        if options:
            data.entity_config[entity_id] = options
        else:
            data.entity_config.pop(entity_id, None)
        for overrides in data.entity_config_overrides.values():
            overrides.pop(entity_id, None)
        self._store.async_schedule_save()
        await self.async_push_entity_config()
        # Settles the conflicts too
        self._async_update_issues()
        self.async_notify()

    async def async_set_entity_config(
        self, entity_id: str, config: dict[str, Any]
    ) -> None:
        """Change the HomeKit options of an entity; none removes them."""
        if config:
            self.data.entity_config[entity_id] = config
        else:
            self.data.entity_config.pop(entity_id, None)
        # These options replace the ones an older bridge had for the entity
        for overrides in self.data.entity_config_overrides.values():
            overrides.pop(entity_id, None)
        self._store.async_schedule_save()
        await self.async_push_entity_config()
        # The page shows Show as from these options
        self.async_notify()

    async def async_push_entity_config(self) -> None:
        """Bring the entity options of the running bridges and accessories in line."""
        await self._async_on_each_running(
            [
                entry.entry_id
                for entry in self.hass.config_entries.async_entries(DOMAIN)
            ],
            lambda entry_id, homekit: homekit.async_update_entity_config(
                self.entity_config_for(entry_id)
            ),
            "Could not update the entity options of %s",
        )

    async def _async_on_each_running(
        self,
        entry_ids: Iterable[str],
        action: Callable[[str, HomeKit], Awaitable[Any]],
        failure: str,
    ) -> set[str]:
        """Run an action on each running bridge or accessory.

        One that fails is logged, and does not keep the others from it.
        Returns the ones that failed.
        """
        running = [
            (entry_data, entry_id)
            for entry_id in entry_ids
            if (entry_data := entry_homekit_data(self.hass, entry_id))
        ]
        results = await asyncio.gather(
            *(action(entry_id, entry_data.homekit) for entry_data, entry_id in running),
            return_exceptions=True,
        )
        failed: set[str] = set()
        for (_, entry_id), result in zip(running, results, strict=True):
            if isinstance(result, BaseException):
                entry = self.hass.config_entries.async_get_entry(entry_id)
                _LOGGER.error(
                    failure, entry.title if entry else entry_id, exc_info=result
                )
                failed.add(entry_id)
        return failed

    async def _async_started(self, _hass: HomeAssistant) -> None:
        """Convert legacy bridges once every entity had the chance to load."""
        try:
            # Before the first reconcile, so no bridge takes what one pairs too
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            ):
                if (
                    entry_is_accessory(entry)
                    and entry.state is ConfigEntryState.LOADED
                    and not accessory_is_pinned(entry)
                ):
                    async_pin_legacy_accessory(self.hass, entry)
            if self._lost:
                await self._async_recover()
            for entry in self._bridge_entries():
                with self._skip_removed():
                    await self._async_convert(entry)
        finally:
            # Bridges wait for this, also when a conversion was cut short
            self._converted.set()
        self._prune_missing = True
        await self.async_reconcile()

    async def async_wait_ready(self, entry_id: str) -> bool:
        """Wait until a bridge can start complete, returning whether it can."""
        await self._converted.wait()
        if tasks := self._pending.get(entry_id):
            await asyncio.gather(*tasks, return_exceptions=True)
        # Also false for one whose conversion never ran
        entry = self.hass.config_entries.async_get_entry(entry_id)
        return entry is not None and CONF_RULES in entry.options

    async def _async_convert(self, entry: HomeKitConfigEntry) -> None:
        """Give a legacy bridge rules, unless it has them already."""
        # Rule changes wait, so a failed conversion does not undo them
        async with self._lock:
            await self._async_convert_now(entry)

    async def _async_convert_now(self, entry: HomeKitConfigEntry) -> None:
        """Give a legacy bridge rules, keeping the places of what it paired.

        One that fails stays as it was and does not start, rather than start
        without its accessories; the next start of Home Assistant tries again.
        """
        if CONF_RULES in entry.options:
            return
        data = self.data
        previous, previous_rules = data.bridges.get(entry.entry_id), data.rules
        try:
            paired = await self._async_paired(entry)
            rules, shared = async_rules_from_legacy_config(
                self.hass, entry_config(entry), paired, self.capacity(entry.entry_id)
            )
            # Home Assistant took over before it converted, so Apple Home's rules
            # keep what it shares and picks, as taking over does for the others;
            # what it had paired stays, and what went to another bridge
            # meanwhile stays there; what else Apple Home never shares stays off
            if data.management == MANAGEMENT_AUTO:
                elsewhere = {
                    entity_id
                    for entry_id, entities in data.bridges.items()
                    if entry_id != entry.entry_id
                    for entity_id in entities
                }
                paired_set = set(paired)
                shared = [
                    entity_id
                    for entity_id in shared
                    if entity_id in paired_set
                    or (
                        entity_id not in elsewhere
                        and not data.rules.never_shares(entity_id)
                    )
                ]
                data.rules = data.rules.with_always(
                    entity_id
                    for entity_id in async_merge_exceptions(
                        self.hass,
                        data.rules,
                        [rules],
                        {entry.entry_id: shared},
                        self.accessory_entries(),
                    )
                    if entity_id in paired_set or not data.rules.never_shares(entity_id)
                )
            data.bridges[entry.entry_id] = shared
            # Saved before the rules, which mark it converted
            await self._store.async_save()
            self._async_write_bridge_rules(entry.entry_id, rules)
        except Exception:
            data.rules = previous_rules
            if previous is None:
                data.bridges.pop(entry.entry_id, None)
            else:
                data.bridges[entry.entry_id] = previous
            _LOGGER.exception(
                "Could not move HomeKit bridge %s to Apple Home, so it does not"
                " start; Home Assistant tries again when it starts next",
                entry.title,
            )
            # Removed while it converted, so there is nothing left to convert
            if self.hass.config_entries.async_get_entry(entry.entry_id) is not None:
                self._not_converted.add(entry.entry_id)
                async_create_not_converted_issue(self.hass, entry)
            return
        if entry.entry_id in self._not_converted:
            self._not_converted.discard(entry.entry_id)
            async_delete_not_converted_issue(self.hass, entry.entry_id)

    @contextmanager
    def _skip_removed(self) -> Generator[None]:
        """Go on with the next bridge when one is removed while it loads."""
        try:
            yield
        except asyncio.CancelledError:
            # Removing an entry cancels loading its accessory IDs
            if (task := asyncio.current_task()) and task.cancelling():
                raise

    async def _async_recover(self) -> None:
        """Give bridges back what they paired, as the Apple Home data is lost.

        The user manages them then, as which ones Home Assistant managed is
        lost too. What they paired that no rules pick is from before.
        """
        data = self.data
        async with self._lock:
            allocated: dict[str, list[str]] = {}
            for entry in self._bridge_entries():
                if entry.entry_id not in self._lost:
                    continue
                with self._skip_removed():
                    try:
                        allocated[entry.entry_id] = await self._async_allocated(
                            entry.entry_id
                        )
                    except Exception:
                        _LOGGER.exception(
                            "Could not find what HomeKit bridge %s paired",
                            entry.title,
                        )
            # New bridges paired nothing yet
            if not any(allocated.values()):
                return
            _LOGGER.warning(
                "The Apple Home data is missing, so the HomeKit bridges keep what"
                " they paired, are managed by you, and use the default options"
                " for every entity"
            )
            lookup = LocationLookup(self.hass)
            rules = {entry_id: self.bridge_rules(entry_id) for entry_id in data.bridges}
            for entry_id, entity_ids in allocated.items():
                kept: list[str] = []
                not_picked: list[str] = []
                for entity_id in entity_ids:
                    # One without a state yet is judged once it has one
                    if (state := self.hass.states.get(entity_id)) is None:
                        kept.append(entity_id)
                    elif any(
                        async_match_state(bridge_rules, state, lookup)
                        for bridge_rules in rules.values()
                    ):
                        kept.append(entity_id)
                        if not async_match_state(rules[entry_id], state, lookup):
                            not_picked.append(entity_id)
                data.bridges[entry_id] = kept
                if not_picked:
                    self._async_write_bridge_rules(
                        entry_id, rules[entry_id].with_always(not_picked)
                    )
            data.management = MANAGEMENT_MANUAL
            await self._store.async_save()

    async def _async_paired(self, entry: HomeKitConfigEntry) -> list[str]:
        """Return the entities a legacy bridge had accessories for."""
        entity_filter = FILTER_SCHEMA(entry_config(entry).get(CONF_FILTER, {}))
        ent_reg = er.async_get(self.hass)
        return [
            entity_id
            for entity_id in await self._async_allocated(entry.entry_id)
            if legacy_filter_shares(
                entity_filter, entity_id, ent_reg.async_get(entity_id)
            )
        ]

    async def _async_allocated(self, entry_id: str) -> list[str]:
        """Return the entities a bridge has accessory IDs for."""
        aid_storage = await self.async_aid_storage(entry_id)
        ent_reg = er.async_get(self.hass)
        entity_ids = {
            *(
                entity.entity_id
                for entity in ent_reg.entities.values()
                if entity.disabled_by is None
            ),
            *self.hass.states.async_entity_ids(),
            # One without a unique ID that has not loaded yet is known by its
            # aid, which is kept by entity ID
            *(key for key in aid_storage.allocations if valid_entity_id(key)),
        }
        return sorted(
            entity_id
            for entity_id in entity_ids
            if aid_storage.entity_is_allocated(entity_id)
        )

    @callback
    def async_shutdown(self) -> None:
        """Stop following changes."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        self._debouncer.async_shutdown()
        self._notify_debouncer.async_shutdown()

    @callback
    def async_notify(self) -> None:
        """Tell the Apple Home page soon, once for a burst of changes."""
        self._notify_debouncer.async_schedule_call()

    @callback
    def _async_send_update(self) -> None:
        self.revision += 1
        async_dispatcher_send(self.hass, SIGNAL_APPLE_HOME_UPDATED)

    @callback
    def async_schedule_reconcile(self) -> None:
        """Bring the bridges in line with the rules soon."""
        if self.hass.state is CoreState.running:
            self._debouncer.async_schedule_call()

    @callback
    def _async_status_changed(self, entry_id: str) -> None:
        """Follow a bridge or accessory that started, stopped or paired."""
        if entry_data := entry_homekit_data(self.hass, entry_id):
            homekit = entry_data.homekit
            if homekit.status == STATUS_RUNNING and entry_id in self.data.bridges:
                # Catch up with what Apple Home decided while the bridge
                # started, which it could not take then
                self._push_pending.add(entry_id)
                self.async_schedule_reconcile()
            if homekit.status == STATUS_RUNNING and entry_id in self.data.pending_moves:
                # Started late, so its entity leaves its bridges now
                self.hass.async_create_task(self._async_finish_move(entry_id))
            if (driver := homekit.driver) and driver.state.paired:
                async_delete_new_bridge_issue(self.hass, entry_id)
        self.async_notify()

    @callback
    def _async_entry_changed(
        self,
        change: ConfigEntryChange,
        entry: ConfigEntry,  # pylint: disable=home-assistant-use-typed-config-entry
    ) -> None:
        if entry.domain != DOMAIN:
            return
        # An accessory removed on the integrations page frees its entity
        if change in (ConfigEntryChange.ADDED, ConfigEntryChange.REMOVED):
            self.async_schedule_reconcile()
        # One removed before it ran has no move left to finish
        if (
            change is ConfigEntryChange.REMOVED
            and entry.entry_id in self.data.pending_moves
        ):
            self.data.pending_moves.discard(entry.entry_id)
            self._store.async_schedule_save()
        self.async_notify()

    def _bridge_entries(self) -> list[HomeKitConfigEntry]:
        return [
            entry
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            )
            if not entry_is_accessory(entry)
        ]

    @property
    def paused(self) -> bool:
        """Return whether Apple Home is switched off, so nothing may announce itself."""
        return self.data.paused

    def accessory_entries(self) -> dict[str, HomeKitConfigEntry]:
        """Return the entries that pair one entity, keyed by that entity."""
        return {
            entity_id: entry
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            )
            if entry_is_accessory(entry) and (entity_id := accessory_entity_id(entry))
        }

    def accessory_entries_of(self, entity_id: str) -> list[HomeKitConfigEntry]:
        """Return every entry that pairs an entity, as setups from before can."""
        return [
            entry
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            )
            if entry_is_accessory(entry) and accessory_entity_id(entry) == entity_id
        ]

    def bridge_rules(self, entry_id: str) -> Rules:
        """Return the rules of a bridge itself."""
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry is None or (stored := entry.options.get(CONF_RULES)) is None:
            # A legacy bridge gets its rules once Home Assistant has started
            return Rules.empty()
        cached = self._rules_cache.get(entry_id)
        if cached is None or cached[0] is not entry.options:
            cached = (entry.options, Rules.from_dict(stored))
            self._rules_cache[entry_id] = cached
        return cached[1]

    def _rules_entry(self, entry_id: str | None) -> str | None:
        """Return the bridge whose rules apply, or None for Apple Home's own.

        Apple Home's rules apply to every bridge while Home Assistant manages
        them; otherwise the main bridge's stand for Apple Home as a whole.
        """
        if self.data.management == MANAGEMENT_AUTO:
            return None
        return entry_id or self.data.main_bridge

    def _rule_scopes(self, skip: Collection[str] = ()) -> list[str | None]:
        """Return each set of rules that applies: Apple Home's, or every bridge's."""
        if self.data.management == MANAGEMENT_AUTO:
            return [None]
        return [entry_id for entry_id in self.data.bridges if entry_id not in skip]

    def rules_for(self, entry_id: str | None) -> Rules:
        """Return the rules a bridge follows; None means Apple Home as a whole."""
        if (rules_entry := self._rules_entry(entry_id)) is None:
            return self.data.rules
        return self.bridge_rules(rules_entry)

    @callback
    def _async_check_converted(self, entry_ids: Iterable[str | None]) -> None:
        """Raise when rules would go to a bridge that is not converted yet.

        Its conversion is skipped once it has rules, so it would start
        without what it paired.
        """
        for entry_id in entry_ids:
            if (
                (rules_entry := self._rules_entry(entry_id)) is not None
                and (entry := self.hass.config_entries.async_get_entry(rules_entry))
                and CONF_RULES not in entry.options
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="bridge_not_converted",
                    translation_placeholders={"bridge": entry.title},
                )

    @callback
    def _async_store_rules(self, entry_id: str | None, rules: Rules) -> None:
        """Save the rules a bridge follows; None means Apple Home as a whole."""
        if (rules_entry := self._rules_entry(entry_id)) is None:
            self.data.rules = rules
            self._store.async_schedule_save()
        else:
            self._async_write_bridge_rules(rules_entry, rules)

    @callback
    def _async_write_bridge_rules(self, entry_id: str, rules: Rules) -> None:
        if entry := self.hass.config_entries.async_get_entry(entry_id):
            self.hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_RULES: rules.as_dict()}
            )

    def capacity(self, entry_id: str) -> int:
        """Return how many entities fit on a bridge."""
        # The bridge itself and each device with triggers take a slot
        return MAX_DEVICES - 1 - len(self.trigger_devices(entry_id))

    def bridges_sharing(self, entity_id: str) -> list[str]:
        """Return the bridges an entity is on."""
        return [
            entry_id
            for entry_id, entities in self.data.bridges.items()
            if entity_id in entities
        ]

    def bridge_entities(self, entry_id: str) -> list[str]:
        """Return the entities a bridge shares."""
        return list(self.data.bridges.get(entry_id, []))

    def _fill_order(self) -> list[str]:
        """Return the bridges in the order they take new entities."""
        main = self.data.main_bridge
        others = [entry_id for entry_id in self.data.bridges if entry_id != main]
        if main is None:
            return others
        if self.data.management == MANAGEMENT_AUTO:
            return [main, *others]
        # The main bridge takes what no other bridge picks
        return [*others, main]

    @callback
    def async_add_bridge(self, entry: HomeKitConfigEntry) -> None:
        """Start managing a bridge when its entry is set up."""
        data = self.data
        if entry.entry_id not in data.bridges:
            self._async_take_bridges([entry])
            # Bridges YAML imports keep what they have, like the ones that
            # existed before Apple Home, so the user manages the bridges then
            if CONF_RULES not in entry.options and data.management == MANAGEMENT_AUTO:
                self._async_manage_manually()
        if self.hass.state is CoreState.running and CONF_RULES not in entry.options:
            self._async_track(entry.entry_id, self._async_convert(entry))
        self._store.async_schedule_save()
        self.async_schedule_reconcile()

    @callback
    def _async_take_bridges(self, entries: Iterable[HomeKitConfigEntry]) -> None:
        """Start managing bridges; the first brings the rules chosen setting it up."""
        data = self.data
        first = not data.bridges
        for entry in entries:
            data.bridges.setdefault(entry.entry_id, [])
        if data.main_bridge not in data.bridges:
            data.main_bridge = next(iter(data.bridges), None)
        if first and data.main_bridge is not None:
            main = self.hass.config_entries.async_get_entry(data.main_bridge)
            if main is not None and CONF_RULES in main.options:
                data.rules = self.bridge_rules(main.entry_id)

    @callback
    def _async_manage_manually(self, keep: Collection[str] = ()) -> None:
        """Let the user manage the bridges, moving nothing.

        The main bridge takes Apple Home's rules; the others keep what they
        have, without taking more, except the ones to keep the rules of.
        What a repair asks about stays a question, not an exception.
        """
        data = self.data
        for entry_id, entities in data.bridges.items():
            if entry_id in keep:
                continue
            # Legacy bridges get their rules when they are converted
            if (
                entry := self.hass.config_entries.async_get_entry(entry_id)
            ) and CONF_RULES in entry.options:
                self._async_write_bridge_rules(
                    entry_id,
                    data.rules
                    if entry_id == data.main_bridge
                    else Rules.empty().with_always(
                        entity_id
                        for entity_id in entities
                        if entity_id not in self.no_longer_matching.get(entry_id, ())
                    ),
                )
        data.management = MANAGEMENT_MANUAL

    async def async_reconcile(self, push: Iterable[str] = ()) -> None:
        """Assign new entities to bridges and update the bridges and repairs.

        The bridges to push to also when their entities did not change, like
        after a rule change took some off.
        """
        if self.hass.state is not CoreState.running:
            return
        async with self._lock:
            changed = self._async_assign()
            # The entities waiting for it take it right away
            if await self._async_add_overflow_bridge():
                changed |= self._async_assign()
            self._async_update_issues()
            if changed:
                self._store.async_schedule_save()
            pending, self._push_pending = self._push_pending, set()
            await self._async_push(changed.union(push, pending))
            # Under the lock, so nothing assigns to them or switches the
            # management while they go
            for entry_id in self._unused_bridges():
                # Paired while another was being removed
                if not self._unpaired(entry_id):
                    continue
                try:
                    await self._async_remove_unpaired(entry_id)
                except Exception:
                    _LOGGER.exception(
                        "Could not remove unused HomeKit bridge %s", entry_id
                    )
        self.async_notify()

    def _unused_bridges(self) -> list[str]:
        """Return the extra bridges Home Assistant added that share nothing.

        Removing them moves nothing. Bridges that still share something stay,
        since moving them would make the Apple Home app see new devices.
        """
        data = self.data
        if data.management != MANAGEMENT_AUTO or any(self.waiting.values()):
            return []
        return [
            entry_id
            for entry_id, entities in data.bridges.items()
            if entry_id != data.main_bridge
            and not entities
            and not self.trigger_devices(entry_id)
            # A paired one stays, or the Apple Home app keeps a bridge that
            # does not respond
            and self._unpaired(entry_id)
        ]

    async def _async_remove_unpaired(self, entry_id: str) -> None:
        """Remove a bridge that is not paired, under the lock.

        It stops first, so it cannot be paired while it is being removed; one
        paired, or given buttons or doorbells, by then starts again.
        """
        entry_data = loaded_entry_data(self.hass, entry_id)
        if entry_data is None or (driver := entry_data.homekit.driver) is None:
            return
        entry = self.hass.config_entries.async_get_entry(entry_id)
        title = entry.title if entry else entry_id
        if not await self.hass.config_entries.async_unload(entry_id):
            _LOGGER.warning("Could not stop HomeKit bridge %s to remove it", title)
            return
        try:
            # Pairing and the options flow do not wait for the lock
            if driver.state.paired or self.trigger_devices(entry_id):
                await self._async_start_again(entry_id, title)
                return
            await self.async_remove_entry(entry_id)
        except Exception:
            await self.async_keep_bridge_not_removed(entry_id)
            raise

    async def async_keep_bridge_not_removed(self, entry_id: str) -> None:
        """Keep a bridge that could not be removed, as one that shares nothing.

        One that stopped to be removed starts again; one that failed to stop
        needs Home Assistant to restart.
        """
        if (entry := self.hass.config_entries.async_get_entry(entry_id)) is None:
            return
        # Takeover dropped it before removing it
        self.data.bridges.setdefault(entry_id, [])
        if entry.state is ConfigEntryState.NOT_LOADED:
            await self._async_start_again(entry_id, entry.title)

    async def _async_start_again(self, entry_id: str, title: str) -> None:
        """Set up a bridge again that stopped to be removed."""
        if not await self.hass.config_entries.async_setup(entry_id):
            _LOGGER.warning("HomeKit bridge %s did not start again", title)

    def _unpaired(self, entry_id: str) -> bool:
        """Return if a bridge runs, and is not paired.

        Only a running one knows whether it is paired.
        """
        return (
            (entry_data := running_entry_data(self.hass, entry_id)) is not None
            and (driver := entry_data.homekit.driver) is not None
            and not driver.state.paired
        )

    async def _async_push(self, entry_ids: Iterable[str]) -> None:
        """Bring running bridges in line with their entities."""
        failed = await self._async_on_each_running(
            entry_ids,
            lambda _, homekit: homekit.async_sync_bridged_entities(),
            "Could not update the entities of %s",
        )
        # Tried again on the next reconcile, as their entities did not change
        self._push_pending.update(failed.intersection(self.data.bridges))

    @callback
    def _async_assign(self) -> set[str]:
        """Update the entities of each bridge, returning the bridges that changed."""
        states = {state.entity_id: state for state in self.hass.states.async_all()}
        lookup = LocationLookup(self.hass)
        changed = self._async_prune(states)
        self._async_find_no_longer_matching(states, lookup)
        return changed | self._async_add_new(states, lookup)

    @callback
    def _async_prune(self, states: Mapping[str, State]) -> set[str]:
        """Drop gone bridges and entities, returning the bridges that changed."""
        hass = self.hass
        data = self.data
        ent_reg = er.async_get(hass)
        for entry_id in [
            entry_id
            for entry_id in data.bridges
            if hass.config_entries.async_get_entry(entry_id) is None
        ]:
            _LOGGER.info("Dropping HomeKit bridge %s, as its entry is gone", entry_id)
            self.async_drop_bridge(entry_id)

        changed: set[str] = set()
        added_states, self._added_states = self._added_states, set()
        # Entities without a registry entry have no removal event, so one is
        # only gone when it is still missing once Home Assistant has started
        prune_missing, self._prune_missing = self._prune_missing, False
        removed, self._removed_entities = self._removed_entities, set()
        for entry_id, entities in data.bridges.items():
            # Entities removed from Home Assistant leave the bridge
            keep = [
                entity_id
                for entity_id in entities
                if entity_id in states
                or ent_reg.async_get(entity_id) is not None
                or (not prune_missing and entity_id not in removed)
            ]
            if keep != entities:
                entry = hass.config_entries.async_get_entry(entry_id)
                for entity_id in set(entities).difference(keep):
                    _LOGGER.info(
                        "HomeKit bridge %s no longer shares %s, which is gone",
                        entry.title if entry else entry_id,
                        entity_id,
                    )
                data.bridges[entry_id] = keep
                changed.add(entry_id)
            # A running bridge skips entities without a state, so add them now
            if not added_states.isdisjoint(keep):
                changed.add(entry_id)
        # Its state goes after the registry entry, so the entity leaves then
        self._removed_entities |= removed.intersection(states)
        return changed

    @callback
    def _async_find_no_longer_matching(
        self, states: Mapping[str, State], lookup: LocationLookup
    ) -> None:
        """Note the entities a bridge has that its rules no longer pick."""
        self.no_longer_matching = {}
        for entry_id, entities in self.data.bridges.items():
            rules = self.rules_for(entry_id)
            for entity_id in entities:
                state = states.get(entity_id)
                # Without a state there is nothing to judge it on yet
                if state is None or state.state == STATE_UNAVAILABLE:
                    continue
                if not async_match_state(rules, state, lookup):
                    self.no_longer_matching.setdefault(entry_id, set()).add(entity_id)

    @callback
    def _async_add_new(
        self, states: Mapping[str, State], lookup: LocationLookup
    ) -> set[str]:
        """Put entities the rules pick on a bridge, returning the bridges that changed.

        One that only full bridges pick waits for room.
        """
        hass = self.hass
        data = self.data
        # A disabled bridge does not run, and one from before not converted
        # yet does not start, so new entities go elsewhere
        order = [
            entry_id
            for entry_id in self._fill_order()
            if (entry := hass.config_entries.async_get_entry(entry_id))
            and entry.disabled_by is None
            and CONF_RULES in entry.options
        ]
        self.waiting = {}
        # Nothing is shared before Apple Home is set up
        if not order:
            return set()
        auto = data.management == MANAGEMENT_AUTO
        # Only the rules that decide: Apple Home's, or each bridge's
        rules: dict[str | None, Rules] = (
            {None: self.rules_for(None)}
            if auto
            else {entry_id: self.rules_for(entry_id) for entry_id in order}
        )
        capacity = {entry_id: self.capacity(entry_id) for entry_id in order}
        # Bridges from before can share an entity more than once
        assigned = {
            entity_id for entities in data.bridges.values() for entity_id in entities
        }
        accessories = self.accessory_entries()
        changed: set[str] = set()
        for entity_id, state in states.items():
            if entity_id in assigned or entity_id in accessories:
                continue
            target: str | None = None
            # The bridge it waits for; Apple Home as a whole when it manages them
            waits_for: str | None = None
            if auto:
                if not async_match_state(rules[None], state, lookup):
                    continue
                target = next(
                    (e for e in order if len(data.bridges[e]) < capacity[e]), None
                )
            else:
                for entry_id in order:
                    if not async_match_state(rules[entry_id], state, lookup):
                        continue
                    if len(data.bridges[entry_id]) < capacity[entry_id]:
                        target = entry_id
                        break
                    waits_for = waits_for or entry_id
                else:
                    if waits_for is None:
                        continue
            if target is None:
                self.waiting.setdefault(waits_for, set()).add(entity_id)
                continue
            data.bridges[target].append(entity_id)
            changed.add(target)
        return changed

    @callback
    def _async_update_issues(self) -> None:
        """Raise and clear the repairs about what the bridges share."""
        # Which entities a legacy bridge shares is known once it is converted;
        # one that failed still has its options at stake
        if self._converted.is_set() and not self._not_converted:
            self._async_settle_option_conflicts()
        async_update_bridge_issues(self.hass, self)
        pending, cleared = self._async_track_new_accessories()
        async_update_new_accessory_issues(self.hass, pending, cleared)
        async_update_option_conflict_issues(self.hass, self)

    @callback
    def _async_track_new_accessories(self) -> tuple[list[str], list[str]]:
        """Return the new TVs, cameras and locks to ask about, and the ones no longer new."""
        data = self.data
        # Nothing is suggested before Apple Home is set up, or once it is gone,
        # and the next setup looks at what is there afresh
        if not data.bridges and not self.accessory_entries():
            cleared, data.new_accessories = data.new_accessories, []
            if cleared or data.known_suggestions is not None:
                data.known_suggestions = None
                self._store.async_schedule_save()
            return [], cleared
        suggested = [
            suggestion[CONF_ENTITY_ID]
            for suggestion in self.async_suggestions()
            if suggestion["reason"] == SuggestionReason.NOT_SHARED
        ]
        suggested_ids = set(suggested)
        # Shared ones are seen too, so stopping sharing them raises nothing
        seen = suggested_ids | self._shared_needing_accessory_mode()
        if data.known_suggestions is None:
            # The ones there when Apple Home was set up are not new, also
            # ones whose integration has not loaded yet, like a TV that is off
            data.known_suggestions = seen | {
                entity.entity_id
                for entity in er.async_get(self.hass).entities.values()
                if entity_needs_accessory_mode(entity)
            }
            self._store.async_schedule_save()
            return [], []
        pending = list(
            dict.fromkeys(
                entity_id
                for entity_id in (
                    *data.new_accessories,
                    *(e for e in suggested if e not in data.known_suggestions),
                )
                if entity_id in suggested_ids
            )
        )
        cleared = [e for e in data.new_accessories if e not in pending]
        # One whose state went, like during a reload, is new again when it returns
        gone = {e for e in cleared if self.hass.states.get(e) is None}
        if (
            pending != data.new_accessories
            or not data.known_suggestions.issuperset(seen)
            or gone
        ):
            data.new_accessories = pending
            data.known_suggestions.update(seen)
            data.known_suggestions -= gone
            self._store.async_schedule_save()
        return pending, cleared

    def _shared_needing_accessory_mode(self) -> set[str]:
        """Return the TVs, cameras and locks shared, on a bridge or on their own."""
        bridged = {
            entity_id
            for entities in self.data.bridges.values()
            for entity_id in entities
            if (state := self.hass.states.get(entity_id))
            and state_needs_accessory_mode(state)
        }
        return bridged | set(self.accessory_entries())

    async def async_wait_running(self, entry_id: str) -> bool:
        """Wait until a bridge or accessory runs, returning whether it does."""
        running = asyncio.Event()

        @callback
        def _check(*_args: Any) -> None:
            if running_entry_data(self.hass, entry_id):
                running.set()

        unsub = async_dispatcher_connect(self.hass, SIGNAL_STATUS_CHANGED, _check)
        _check()
        try:
            async with asyncio.timeout(PAIRING_CODE_TIMEOUT):
                await running.wait()
        except TimeoutError:
            _LOGGER.debug("%s did not start in time", entry_id)
        finally:
            unsub()
        return running.is_set()

    async def _async_add_overflow_bridge(self) -> bool:
        """Add the next bridge when the last one is full, under the lock.

        Returns whether one was added. When none is, the entities stay
        waiting, which the Apple Home page shows.
        """
        if (
            not self.waiting.get(None)
            or self.data.management != MANAGEMENT_AUTO
            or self.paused
        ):
            return False
        try:
            return await self._async_add_bridge_for_waiting()
        except Exception:
            _LOGGER.exception("Could not add a bridge for the entities waiting for one")
            return False

    async def _async_add_bridge_for_waiting(self) -> bool:
        network: dict[str, Any] = {}
        if self.data.main_bridge and (
            main := self.hass.config_entries.async_get_entry(self.data.main_bridge)
        ):
            network = {
                key: main.data[key]
                for key in (CONF_IP_ADDRESS, CONF_ADVERTISE_IP)
                if key in main.data
            }
        try:
            entry = await self.async_create_bridge_entry(None, Rules.empty(), network)
        # Not expected: the bridge step does not abort
        except EntryNotCreated as err:
            _LOGGER.warning(
                "Could not add a bridge for the entities waiting for one: %s",
                err.reason,
            )
            return False
        try:
            # Pausing Apple Home and removing an entry do not wait for the lock
            if self.paused or not any(
                entry_id != entry.entry_id for entry_id in self.data.bridges
            ):
                await self.async_remove_entry(entry.entry_id)
                return False
            if entry.entry_id not in self.data.bridges:
                # It did not set up; the waiting entities take it all the
                # same, rather than another bridge being added on every
                # reconcile
                _LOGGER.warning(
                    "The added HomeKit bridge %s did not start", entry.title
                )
                self._async_take_bridges([entry])
            async_create_new_bridge_issue(self.hass, entry)
        except Exception:
            # Kept, so the next reconcile does not add another bridge
            if entry.entry_id not in self.data.bridges and (
                self.hass.config_entries.async_get_entry(entry.entry_id)
            ):
                self.data.bridges[entry.entry_id] = []
            raise
        return True

    def _next_bridge_name(self) -> str:
        taken = {
            entry_config(entry).get(CONF_NAME)
            for entry in self.hass.config_entries.async_entries(DOMAIN)
        }
        for name in (FIRST_BRIDGE_NAME, *EXTRA_BRIDGE_NAMES):
            if name not in taken:
                return name
        return f"{FIRST_BRIDGE_NAME} {len(taken) + 1}"

    async def async_remove_entry(self, entry_id: str) -> None:
        """Remove the entry of a bridge, unless the user just did.

        Raises when it does not stop, as removing it would leave it running.
        """
        with suppress(UnknownEntry):
            try:
                unloaded = await self.hass.config_entries.async_unload(entry_id)
            except OperationNotAllowed:
                # Still setting up
                unloaded = False
            if not unloaded:
                entry = self.hass.config_entries.async_get_entry(entry_id)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="entry_not_stopped",
                    translation_placeholders={
                        "name": entry.title if entry else entry_id
                    },
                )
            await self.hass.config_entries.async_remove(entry_id)

    async def _async_create_entry(
        self, source: str, data: dict[str, Any]
    ) -> HomeKitConfigEntry:
        """Create an entry through the config flow, raising when it is not."""
        if self.paused:
            raise EntryNotCreated(ERR_PAUSED)
        result = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        if result["type"] is not FlowResultType.CREATE_ENTRY:
            raise EntryNotCreated(result.get("reason") or "not_created")
        entry: HomeKitConfigEntry = result["result"]
        return entry

    async def async_add_bridge_for_user(
        self, name: str | None, rules: Rules
    ) -> HomeKitConfigEntry:
        """Add a bridge the user asked for, so the user manages the bridges.

        The first bridge is like setting up Apple Home again: its rules become
        Apple Home's, and Home Assistant keeps managing the bridges. Raises
        EntryNotCreated when it is not added, and then the bridges are managed
        as before.
        """
        data = self.data
        # Under the lock, so the empty bridge is not removed as unused before
        # the user manages the bridges
        async with self._lock:
            switched = data.management == MANAGEMENT_AUTO and bool(data.bridges)
            entry = await self.async_create_bridge_entry(name, rules)
            if switched:
                self._async_manage_manually(keep=[entry.entry_id])
                self._store.async_schedule_save()
        if switched:
            # The bridge is there, so a retry must not add another one; the
            # next reconcile catches up
            try:
                await self.async_reconcile(data.bridges)
            except Exception:
                _LOGGER.exception("Could not share with the new HomeKit bridge yet")
                self.async_schedule_reconcile()
        return entry

    async def async_create_bridge_entry(
        self,
        name: str | None,
        rules: Rules,
        network: Mapping[str, Any] | None = None,
    ) -> HomeKitConfigEntry:
        """Create a bridge entry with its rules, and network settings if given.

        Raises EntryNotCreated when it is not created.
        """
        return await self._async_create_entry(
            "bridge",
            {
                CONF_NAME: name or self._next_bridge_name(),
                CONF_RULES: rules.as_dict(),
                **(network or {}),
            },
        )

    async def async_create_accessory_entry(self, entity_id: str) -> HomeKitConfigEntry:
        """Pair an entity on its own, taking it off any bridge.

        Raises EntryNotCreated when it is not created.
        """
        return await self._async_change_entity(
            entity_id, self._async_create_accessory_entry(entity_id)
        )

    def is_new_camera(self, entity_id: str) -> bool:
        """Return if a camera is not shared and has no options, so it streams as is."""
        return (
            split_entity_id(entity_id)[0] == CAMERA_DOMAIN
            and entity_id not in self.data.entity_config
            and entity_id not in self.accessory_entries()
            and not self.bridges_sharing(entity_id)
        )

    async def _async_create_accessory_entry(self, entity_id: str) -> HomeKitConfigEntry:
        if entry := self.accessory_entries().get(entity_id):
            return entry
        if self.hass.states.get(entity_id) is None:
            raise EntryNotCreated("not_found")
        # Its accessory would use the shared options, so the user picks first
        if entity_id in self.option_conflicts:
            raise EntryNotCreated(ERR_OPTION_CONFLICT)
        bridged_on = self.bridges_sharing(entity_id)
        flow_data: dict[str, Any] = {CONF_ENTITY_ID: entity_id}
        if bridged_on:
            # It links its sensors as its bridges did
            flow_data[CONF_UNIQUE_LINKED_SENSORS] = all(
                entry.data.get(CONF_UNIQUE_LINKED_SENSORS, False)
                for entry_id in bridged_on
                if (entry := self.hass.config_entries.async_get_entry(entry_id))
            )
        # One from a bridge keeps what it used there
        camera_defaults = self.is_new_camera(entity_id)
        seeded = {CONF_VIDEO_CODEC: VIDEO_CODEC_COPY}
        if camera_defaults:
            self.data.entity_config[entity_id] = seeded
        try:
            entry = await self._async_create_entry("accessory", flow_data)
        except EntryNotCreated:
            # A later try is a first time too, unless options were saved
            # meanwhile
            if camera_defaults and self.data.entity_config.get(entity_id) is seeded:
                self.data.entity_config.pop(entity_id)
            raise
        # Renamed meanwhile, its entry has the new ID
        entity_id = accessory_entity_id(entry) or entity_id
        self.data.dismissed_suggestions.discard(entity_id)
        self._store.async_schedule_save()
        # Rules saved while its entry was created may have bridged it
        bridged_on = self.bridges_sharing(entity_id)
        # The bridged copy and its options stay until the accessory runs, also
        # when Home Assistant stops meanwhile
        if bridged_on:
            self.data.pending_moves.add(entry.entry_id)
            self._store.async_schedule_save()
        if bridged_on and not await self.async_wait_running(entry.entry_id):
            _LOGGER.warning(
                "%s did not start on its own yet, so it stays on its bridge until"
                " it does",
                entity_id,
            )
            return entry
        await self._async_finish_move(entry.entry_id)
        return entry

    async def _async_finish_move(self, entry_id: str) -> None:
        """Take an entity paired on its own off its bridges, once that runs."""
        # As it is now, after waiting for the accessory to start and for
        # the lock, which a rename does not wait for
        async with self._lock:
            entry = self.hass.config_entries.async_get_entry(entry_id)
            # Stopped meanwhile, so its bridged copy waits for its next start
            if (
                entry_id in self.data.pending_moves
                and entry is not None
                and entry_is_accessory(entry)
                and running_entry_data(self.hass, entry_id) is None
            ):
                return
            self.data.pending_moves.discard(entry_id)
            self._store.async_schedule_save()
            # Also one switched to a bridge since, which moves nothing
            if (
                entry is None
                or not entry_is_accessory(entry)
                or (entity_id := accessory_entity_id(entry)) is None
            ):
                return
            bridged_on = self.bridges_sharing(entity_id)
            for target in self._rule_scopes():
                rules = self.rules_for(target)
                if entity_id in rules.always:
                    self._async_store_rules(target, rules.without_exception(entity_id))
            self._async_unassign([entity_id], bridged_on)
            self._store.async_schedule_save()
        await self.async_reconcile(bridged_on)

    @callback
    def async_entry_removed(self, entry: HomeKitConfigEntry) -> None:
        """Forget a bridge or accessory whose entry was deleted.

        With nothing left, setting Apple Home up again starts it switched on.
        """
        if self.data.paused and not any(
            other.entry_id != entry.entry_id
            for other in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            )
        ):
            self.data.paused = False
            self._store.async_schedule_save()
        if not entry_is_accessory(entry):
            self.async_remove_bridge(entry)

    @callback
    def async_remove_bridge(self, entry: HomeKitConfigEntry) -> None:
        """Forget a bridge whose entry was deleted."""
        self.async_drop_bridge(entry.entry_id)
        self._store.async_schedule_save()
        self.async_schedule_reconcile()
        self.async_notify()

    @callback
    def async_drop_bridge(self, entry_id: str) -> None:
        """Stop managing a bridge, and drop its repairs."""
        async_delete_bridge_issues(self.hass, entry_id)
        # Also one that failed to convert, which holds back the option repairs
        self._not_converted.discard(entry_id)
        if self.data.bridges.pop(entry_id, None) is None:
            return
        self._rules_cache.pop(entry_id, None)
        if self.data.main_bridge == entry_id:
            self.data.main_bridge = next(iter(self.data.bridges), None)
        # Like a new setup, the first bridge added again is managed for the user
        if not self.data.bridges:
            self.data.management = MANAGEMENT_AUTO

    @callback
    def async_set_main_bridge(self, entry_id: str) -> None:
        """Make a bridge the one that takes what no other bridge picks.

        The websocket API only passes a bridge Apple Home manages.
        """
        data = self.data
        previous = data.main_bridge
        if previous == entry_id:
            return
        data.main_bridge = entry_id
        self._store.async_schedule_save()
        self.async_schedule_reconcile()
        self.async_notify()

    @callback
    def async_preview(self, entry_id: str | None, rules: Rules) -> Preview:
        """Return what saving the rules of a bridge, or Apple Home, would do."""
        data = self.data
        # The main bridge's rules stand for Apple Home while the user manages them
        if (rules_entry := self._rules_entry(entry_id)) is None:
            scope = list(data.bridges)
        else:
            scope = [rules_entry]
        return async_preview_rules(
            self.hass,
            rules,
            self.rules_for(entry_id),
            data.bridges,
            scope,
            self.accessory_entries(),
        )

    async def async_set_rules(
        self,
        entry_id: str | None,
        rules: Rules,
        unmatched: Unmatched,
        preview_token: str | None = None,
    ) -> None:
        """Save the rules of a bridge, or Apple Home, deciding on paired entities.

        Raises ChangeNotApplied when the bridge is gone, or the preview the
        user confirmed is no longer what saving does, and HomeAssistantError
        when the bridge is not converted yet.
        """
        async with self._lock:
            if entry_id is not None and entry_id not in self.data.bridges:
                raise ChangeNotApplied("not_found")
            self._async_check_converted([entry_id])
            # The main bridge's rules stand for Apple Home while the user
            # manages them
            entry_id = self._rules_entry(entry_id)
            preview = self.async_preview(entry_id, rules)
            if (
                preview_token is not None
                and self.rules_preview_token(entry_id, rules, preview) != preview_token
            ):
                raise ChangeNotApplied(ERR_PREVIEW_OUTDATED)
            if unmatched == Unmatched.KEEP:
                rules = rules.with_always(preview.no_longer_matching)
            elif entry_id is None or self.data.management == MANAGEMENT_AUTO:
                self._async_unassign(preview.no_longer_matching)
            else:
                # Only the bridge the preview covered
                self._async_unassign(preview.no_longer_matching, [entry_id])
                self._async_keep_off_bridges(preview.no_longer_matching, [entry_id])
            self._async_store_rules(entry_id, rules)
            self._store.async_schedule_save()
        await self.async_reconcile(self.data.bridges)

    async def async_resolve_no_longer_matching(
        self,
        entry_id: str,
        unmatched: Unmatched,
        entity_ids: Collection[str] | None = None,
    ) -> None:
        """Keep or remove the paired entities a bridge's rules no longer share.

        Only the given ones, as the user saw them, when given; others that
        stopped matching since are asked about again.
        """
        await self.async_reconcile()
        async with self._lock:
            # Deleted meanwhile, so there is nothing to decide
            if entry_id not in self.data.bridges:
                return
            entities = self.no_longer_matching.get(entry_id, set())
            if entity_ids is not None:
                entities = entities.intersection(entity_ids)
            if unmatched == Unmatched.KEEP:
                # A bridge not converted yet has none, and gets no rules here
                if entities:
                    self._async_store_rules(
                        entry_id,
                        self.rules_for(entry_id).with_always(sorted(entities)),
                    )
            else:
                self._async_unassign(entities, [entry_id])
                self._async_keep_off_bridges(entities, [entry_id])
            self._store.async_schedule_save()
        await self.async_reconcile([entry_id])

    @callback
    def _async_keep_off_bridges(
        self, entity_ids: Collection[str], skip: Collection[str] = ()
    ) -> None:
        """Keep the bridges whose rules pick the entities from taking them.

        Bridges that share an entity already keep it.
        """
        lookup = LocationLookup(self.hass)
        for target in self._rule_scopes(skip):
            rules = self.rules_for(target)
            shared = set() if target is None else set(self.data.bridges[target])
            picked = [
                entity_id
                for entity_id in entity_ids
                if entity_id not in shared
                and _rules_take(
                    rules, entity_id, self.hass.states.get(entity_id), lookup
                )
            ]
            if picked:
                self._async_store_rules(target, rules.with_never(picked))

    @callback
    def _async_unassign(
        self, entity_ids: Iterable[str], entry_ids: Iterable[str] | None = None
    ) -> None:
        """Take entities off bridges."""
        entity_ids = set(entity_ids)
        bridges = self.data.bridges
        for entry_id in entry_ids if entry_ids is not None else list(bridges):
            bridges[entry_id] = [e for e in bridges[entry_id] if e not in entity_ids]

    @callback
    def async_preview_management(self, management: str) -> Preview:
        """Return what switching who manages the bridges would do."""
        if management in (self.data.management, MANAGEMENT_MANUAL):
            return Preview([], [])
        return async_preview_take_over(self)

    def rules_preview_token(
        self, entry_id: str | None, rules: Rules, preview: Preview
    ) -> str:
        """Return the token of a rules preview, bound to the rules and their bridges."""
        return preview.token(
            self.data.management, self._rules_entry(entry_id), rules.as_dict()
        )

    def management_preview_token(self, preview: Preview) -> str:
        """Return the token of a preview of switching who manages the bridges."""
        return preview.token(self.data.management, self.data.main_bridge)

    async def async_set_management(
        self, management: str, preview_token: str | None = None
    ) -> None:
        """Switch between Home Assistant and the user managing the bridges.

        Raises ChangeNotApplied when the preview the user confirmed is no
        longer what switching does, or when Apple Home is paused.
        """
        data = self.data
        # Nothing else changes the bridges while they are planned and moved
        async with self._lock:
            # Only running bridges are merged, and none runs while paused
            if management == MANAGEMENT_AUTO and self.paused:
                raise ChangeNotApplied(ERR_PAUSED)
            taking_over = (
                management == MANAGEMENT_AUTO and data.management == MANAGEMENT_MANUAL
            )
            # Taking over checks the preview once it has its final plan
            if (
                preview_token is not None
                and not taking_over
                and self.management_preview_token(
                    self.async_preview_management(management)
                )
                != preview_token
            ):
                raise ChangeNotApplied(ERR_PREVIEW_OUTDATED)
            if management == data.management:
                return
            # Its rules become Apple Home's, which are not known before that
            if (
                management == MANAGEMENT_AUTO
                and data.main_bridge
                and (main := self.hass.config_entries.async_get_entry(data.main_bridge))
                and CONF_RULES not in main.options
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="main_bridge_not_converted",
                    translation_placeholders={"bridge": main.title},
                )
            if management == MANAGEMENT_MANUAL:
                self._async_manage_manually()
                self._store.async_schedule_save()
            else:
                await async_take_over(self, preview_token)
        await self.async_reconcile(data.bridges)

    def trigger_devices(self, entry_id: str) -> list[str]:
        """Return the buttons and doorbells a bridge shares.

        Devices that are gone, and child devices, are left out, as the bridge
        skips them.
        """
        if entry := self.hass.config_entries.async_get_entry(entry_id):
            dev_reg = dr.async_get(self.hass)
            return [
                device_id
                for device_id in entry_config(entry).get(CONF_DEVICES, [])
                if dev_reg.async_get(device_id, include_child_devices=False)
            ]
        return []

    async def async_share_entity(self, entity_id: str, share: bool) -> None:
        """Turn sharing an entity on or off, as the entity dialog does.

        Raises EntryNotCreated when there is no bridge to share it on, or
        when its own entry for pairing it on its own cannot be created.
        """
        await self._async_change_entity(
            entity_id, self._async_share_entity(entity_id, share)
        )

    async def _async_change_entity[_T](
        self, entity_id: str, change: Coroutine[Any, Any, _T]
    ) -> _T:
        """Share or pair an entity, one change at a time, to its end.

        Pairing an entity on its own registers its entry before it records
        the move off its bridge, so stopping in between, like when the page
        that asked closes, would keep both.
        """

        async def _change() -> _T:
            # Kept only while a change holds or waits for it
            lock = self._entity_locks.setdefault(entity_id, asyncio.Lock())
            async with lock:
                return await change

        return await asyncio.shield(self.hass.async_create_task(_change()))

    async def _async_share_entity(self, entity_id: str, share: bool) -> None:
        state = self.hass.states.get(entity_id)
        bridged_on = self.bridges_sharing(entity_id)
        accessories = self.accessory_entries_of(entity_id)
        if state is not None:
            needs_accessory = state_needs_accessory_mode(state)
        else:
            # A disabled camera has no state, but must not join a bridge either
            needs_accessory = bool(
                (registry_entry := er.async_get(self.hass).async_get(entity_id))
                and entity_needs_accessory_mode(registry_entry)
            )
        if (needs_accessory and not bridged_on) or accessories:
            if share:
                await self._async_create_accessory_entry(entity_id)
                return
            if not bridged_on:
                # Before it stops, so a bridge whose rules pick it does not
                # take it meanwhile
                async with self._lock:
                    self._async_keep_off_bridges([entity_id])
                    self._store.async_schedule_save()
            # Setups from before Apple Home can pair it more than once
            for accessory in accessories:
                await self.async_remove_entry(accessory.entry_id)
            if not bridged_on:
                return
            # A legacy setup can also share it on a bridge, which stops below

        if not self.data.bridges:
            if share:
                raise EntryNotCreated("not_set_up")
            return
        async with self._lock:
            self._async_share_by_rules(entity_id, state, share, bridged_on)
            self._store.async_schedule_save()
        await self.async_reconcile(bridged_on or self.data.bridges)

    @callback
    def _async_share_by_rules(
        self, entity_id: str, state: State | None, share: bool, bridged_on: list[str]
    ) -> None:
        """Add the exception that shares an entity, or keeps it off the bridges."""
        lookup = LocationLookup(self.hass)
        if share:
            self._async_check_converted([None])
            rules = self.rules_for(None).without_exception(entity_id)
            if not _rules_take(rules, entity_id, state, lookup):
                rules = rules.with_always([entity_id])
            self._async_store_rules(None, rules)
            return
        targets: list[str | None] = list(bridged_on)
        # Another bridge whose rules pick it would take it otherwise
        if self.data.management == MANAGEMENT_MANUAL:
            targets.extend(
                entry_id
                for entry_id in self.data.bridges
                if entry_id not in bridged_on
                and _rules_take(self.bridge_rules(entry_id), entity_id, state, lookup)
            )
        targets = targets or [None]
        self._async_check_converted(targets)
        for target in targets:
            rules = self.rules_for(target).without_exception(entity_id)
            if _rules_take(rules, entity_id, state, lookup):
                rules = rules.with_never([entity_id])
            self._async_store_rules(target, rules)
        self._async_unassign([entity_id])

    @callback
    def async_add_imported_yaml(self, keys: Iterable[str]) -> None:
        """Remember YAML bridges as imported, also after their entry is deleted."""
        keys = set(keys)
        if not keys <= self.data.imported_yaml:
            self.data.imported_yaml |= keys
            self._store.async_schedule_save()

    @callback
    def async_dismiss_suggestion(self, entity_id: str) -> None:
        """Stop suggesting to pair an entity on its own."""
        self.data.dismissed_suggestions.add(entity_id)
        self._async_update_issues()
        self._store.async_schedule_save()
        self.async_notify()

    @callback
    def async_suggestions(self) -> list[dict[str, str]]:
        """Return TVs, cameras and locks that work best paired on their own."""
        lookup = LocationLookup(self.hass)
        accessories = self.accessory_entries()
        bridged = {
            entity_id
            for entities in self.data.bridges.values()
            for entity_id in entities
        }
        suggestions: list[dict[str, str]] = []
        for state in self.hass.states.async_all(ACCESSORY_MODE_DOMAINS):
            entity_id = state.entity_id
            if (
                entity_id in accessories
                or not state_needs_accessory_mode(state)
                or not async_state_is_bridgeable(state)
            ):
                continue
            # A hidden one a bridge shares, as named, still works best on its own
            if entity_id in bridged:
                reason = SuggestionReason.ON_BRIDGE
            elif (
                entry_is_hidden(lookup.entry(entity_id))
                or entity_id in self.data.dismissed_suggestions
            ):
                continue
            else:
                reason = SuggestionReason.NOT_SHARED
            suggestions.append({CONF_ENTITY_ID: entity_id, "reason": reason})
        return suggestions

    async def async_set_enabled(self, enabled: bool) -> None:
        """Pause or resume Apple Home.

        The bridges and accessories stay set up and paired, and only do not
        run while paused, so the integration still loads after a restart.
        Ones the user switched off themselves stay off. Asking again finishes
        what a failed attempt left.
        """
        async with self._pause_lock:
            if self.data.paused is enabled:
                self.data.paused = not enabled
                try:
                    await self._store.async_save()
                except Exception:
                    self.data.paused = enabled
                    raise
                self._pause_pending = {
                    entry.entry_id
                    for entry in self.hass.config_entries.async_loaded_entries(DOMAIN)
                }
            for entry_id in list(self._pause_pending):
                # Setting up again starts it, or leaves it stopped while paused;
                # one removed meanwhile is skipped
                with suppress(UnknownEntry):
                    await self.hass.config_entries.async_reload(entry_id)
                self._pause_pending.discard(entry_id)
        if enabled:
            # Add the bridge that was held back while switched off
            self.async_schedule_reconcile()
        # Also when no bridge reloaded, which would have told the page
        self.async_notify()
