"""Helpers for dealing with entity targets."""

import abc
import asyncio
from collections.abc import Callable, Coroutine, Mapping
import dataclasses
import logging
from logging import Logger
from typing import Any, TypeGuard, override

import probatio

from homeassistant.const import (
    CONF_EXCLUDE,
    ENTITY_MATCH_ALL,
    ENTITY_MATCH_NONE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    async_noop,
    callback,
)
from homeassistant.exceptions import HomeAssistantError

from . import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    group,
    label_registry as lr,
)
from .event import async_track_state_change_event
from .typing import ConfigType

_LOGGER = logging.getLogger(__name__)


@dataclasses.dataclass(slots=True, frozen=True)
class TargetStateChangedData:
    """Data for state change events related to targets.

    `targeted_entity_states` holds the states of all targeted entities as of
    the state change event. State change events are dispatched one event loop
    iteration after the state machine is updated, so the live state machine
    may already contain later changes; this mapping does not. It is only
    valid during the synchronous callback: it is updated in place as
    subsequent events are dispatched.
    """

    state_change_event: Event[EventStateChangedData]
    targeted_entity_ids: set[str]
    targeted_entity_states: Mapping[str, State | None]


def _has_match(ids: str | list[str] | None) -> TypeGuard[str | list[str]]:
    """Check if ids can match anything."""
    return ids not in (None, ENTITY_MATCH_NONE)


class TargetSelection:
    """Class to represent target selection."""

    __slots__ = (
        "area_ids",
        "device_ids",
        "entity_ids",
        "exclude",
        "floor_ids",
        "label_ids",
    )

    def __init__(self, config: ConfigType) -> None:
        """Extract ids from the config."""
        entity_ids: str | list[str] | None = config.get(TargetKey.ENTITY_ID)
        device_ids: str | list[str] | None = config.get(TargetKey.DEVICE_ID)
        area_ids: str | list[str] | None = config.get(TargetKey.AREA_ID)
        floor_ids: str | list[str] | None = config.get(TargetKey.FLOOR_ID)
        label_ids: str | list[str] | None = config.get(TargetKey.LABEL_ID)

        self.entity_ids = (
            set(probatio.EnsureList()(entity_ids)) if _has_match(entity_ids) else set()
        )
        self.device_ids = (
            set(probatio.EnsureList()(device_ids)) if _has_match(device_ids) else set()
        )
        self.area_ids = (
            set(probatio.EnsureList()(area_ids)) if _has_match(area_ids) else set()
        )
        self.floor_ids = (
            set(probatio.EnsureList()(floor_ids)) if _has_match(floor_ids) else set()
        )
        self.label_ids = (
            set(probatio.EnsureList()(label_ids)) if _has_match(label_ids) else set()
        )

        # Entities matched by the exclude block are removed from the resolved
        # target. Config validation prevents nesting exclude blocks.
        self.exclude: TargetSelection | None = None
        if exclude_config := config.get(CONF_EXCLUDE):
            exclude = TargetSelection(exclude_config)
            if exclude.has_any_target:
                self.exclude = exclude

    @property
    def has_any_target(self) -> bool:
        """Determine if any target is present.

        The exclude block is not taken into account, a target consisting of
        only an exclude block doesn't target anything.
        """
        return bool(
            self.entity_ids
            or self.device_ids
            or self.area_ids
            or self.floor_ids
            or self.label_ids
        )


@dataclasses.dataclass(slots=True)
class SelectedEntities:
    """Class to hold the selected entities."""

    # Entity IDs of entities that were explicitly mentioned.
    referenced: set[str] = dataclasses.field(default_factory=set)

    # Entity IDs of entities that were referenced via device/area/floor/label ID.
    # Should not trigger a warning when they don't exist.
    indirectly_referenced: set[str] = dataclasses.field(default_factory=set)

    # Referenced items that could not be found.
    missing_devices: set[str] = dataclasses.field(default_factory=set)
    missing_areas: set[str] = dataclasses.field(default_factory=set)
    missing_floors: set[str] = dataclasses.field(default_factory=set)
    missing_labels: set[str] = dataclasses.field(default_factory=set)

    referenced_devices: set[str] = dataclasses.field(default_factory=set)
    referenced_areas: set[str] = dataclasses.field(default_factory=set)

    def log_missing(self, missing_entities: set[str], logger: Logger) -> None:
        """Log about missing items."""
        parts = []
        for label, items in (
            ("floors", self.missing_floors),
            ("areas", self.missing_areas),
            ("devices", self.missing_devices),
            ("entities", missing_entities),
            ("labels", self.missing_labels),
        ):
            if items:
                parts.append(f"{label} {', '.join(sorted(items))}")

        if not parts:
            return

        logger.warning(
            "Referenced %s are missing or not currently available",
            ", ".join(parts),
        )


@callback
def _add_referenced_device(
    dev_reg: dr.DeviceRegistry, device_id: str, selected: SelectedEntities
) -> None:
    """Add a device and its child devices."""
    selected.referenced_devices.add(device_id)
    selected.referenced_devices.update(
        child_device.id
        for child_device in dr.async_entries_for_parent_device(dev_reg, device_id)
    )


@callback
def _resolve_referenced_devices(
    dev_reg: dr.DeviceRegistry, device_ids: set[str], selected: SelectedEntities
) -> None:
    """Resolve targeted device ids into referenced device ids."""
    for device_id in device_ids:
        device = dev_reg.async_get(device_id)
        if device is None:
            selected.missing_devices.add(device_id)
            selected.referenced_devices.add(device_id)
        elif split_devices := dev_reg.async_get_devices_for_composite_device_id(
            device_id
        ):
            # A multi config entry composite device id is no longer a device itself;
            # it resolves to the devices it was split into so actions targeting it
            # still trickle down. Only the splits are referenced, not the composite id,
            # so a device-id consumer does not act on the same underlying device twice.
            for split_device in split_devices:
                _add_referenced_device(dev_reg, split_device.id, selected)
        else:
            _add_referenced_device(dev_reg, device_id, selected)


def async_extract_referenced_entity_ids(
    hass: HomeAssistant,
    target_selection: TargetSelection,
    expand_group: bool = True,
    *,
    primary_entities_only: bool = True,
) -> SelectedEntities:
    """Extract referenced entity IDs from a target selection.

    When `primary_entities_only` is True (the default), entities with an
    `entity_category` (i.e. config or diagnostic entities) are excluded from
    indirect expansion via device, area, and floor. When False, those entities
    are included. Direct label-to-entity expansion is unaffected by this flag.
    Label targeting via labeled devices or areas follows the same filtering
    rules as other indirect device/area expansion paths: filtered when
    `primary_entities_only` is True, and included when it is False.

    If the target selection has an exclude block, the entities, devices and
    areas it resolves to are removed from the result, regardless of whether
    they were referenced directly or indirectly.
    """
    selected = _async_extract_referenced_entity_ids(
        hass,
        target_selection,
        expand_group,
        primary_entities_only=primary_entities_only,
    )

    if target_selection.exclude is None or not target_selection.has_any_target:
        return selected

    excluded = _async_extract_excluded(hass, target_selection.exclude, expand_group)
    excluded_entity_ids = excluded.referenced | excluded.indirectly_referenced
    selected.referenced -= excluded_entity_ids
    selected.indirectly_referenced -= excluded_entity_ids
    selected.referenced_devices -= excluded.referenced_devices
    selected.referenced_areas -= excluded.referenced_areas
    return selected


def async_extract_excluded_entity_ids(
    hass: HomeAssistant, target_selection: TargetSelection, expand_group: bool = True
) -> set[str]:
    """Extract the entity IDs excluded by the exclude block of a target selection.

    This is only needed by callers which don't resolve the target selection with
    async_extract_referenced_entity_ids, for example when all entities are
    targeted with `entity_id: all`.
    """
    if target_selection.exclude is None:
        return set()
    excluded = _async_extract_excluded(hass, target_selection.exclude, expand_group)
    return excluded.referenced | excluded.indirectly_referenced


def _async_extract_excluded(
    hass: HomeAssistant, exclude: TargetSelection, expand_group: bool
) -> SelectedEntities:
    """Resolve the exclude block of a target selection."""
    # All entities are resolved, so excluding an area also excludes its hidden,
    # config and diagnostic entities when those are part of the targeted entities.
    # Group entities, nested ones included, are kept alongside their members as
    # they are still candidates when targeting all entities, an area, a device,
    # a floor or a label.
    return _async_extract_referenced_entity_ids(
        hass,
        exclude,
        expand_group=expand_group,
        primary_entities_only=False,
        include_hidden=True,
        include_groups=True,
    )


def _async_extract_referenced_entity_ids(
    hass: HomeAssistant,
    target_selection: TargetSelection,
    expand_group: bool,
    *,
    primary_entities_only: bool,
    include_hidden: bool = False,
    include_groups: bool = False,
) -> SelectedEntities:
    """Extract referenced entity IDs from a target selection, ignoring excludes."""
    selected = SelectedEntities()

    if not target_selection.has_any_target:
        return selected

    entity_ids: set[str] | list[str] = target_selection.entity_ids
    if expand_group:
        entity_ids = group.expand_entity_ids(
            hass, entity_ids, include_groups=include_groups
        )

    selected.referenced.update(entity_ids)

    if (
        not target_selection.device_ids
        and not target_selection.area_ids
        and not target_selection.floor_ids
        and not target_selection.label_ids
    ):
        return selected

    entities = er.async_get(hass).entities
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)

    if target_selection.floor_ids:
        floor_reg = fr.async_get(hass)
        for floor_id in target_selection.floor_ids:
            if floor_id not in floor_reg.floors:
                selected.missing_floors.add(floor_id)

    for area_id in target_selection.area_ids:
        if area_id not in area_reg.areas:
            selected.missing_areas.add(area_id)

    _resolve_referenced_devices(dev_reg, target_selection.device_ids, selected)

    if target_selection.label_ids:
        label_reg = lr.async_get(hass)
        for label_id in target_selection.label_ids:
            if label_id not in label_reg.labels:
                selected.missing_labels.add(label_id)

            for entity_entry in entities.get_entries_for_label(label_id):
                if include_hidden or entity_entry.hidden_by is None:
                    selected.indirectly_referenced.add(entity_entry.entity_id)

            # Labeled devices expand like directly targeted devices, children included.
            for device_entry in dr.async_entries_for_label(dev_reg, label_id):
                _add_referenced_device(dev_reg, device_entry.id, selected)

            for area_entry in area_reg.areas.get_areas_for_label(label_id):
                selected.referenced_areas.add(area_entry.id)

    # Find areas for targeted floors
    if target_selection.floor_ids:
        selected.referenced_areas.update(
            area_entry.id
            for floor_id in target_selection.floor_ids
            for area_entry in area_reg.areas.get_areas_for_floor(floor_id)
        )

    selected.referenced_areas.update(target_selection.area_ids)

    if not selected.referenced_areas and not selected.referenced_devices:
        return selected

    def _include_entry(entry: er.RegistryEntry) -> bool:
        """Return True if the entry should be included in indirect expansion."""
        if not include_hidden and entry.hidden_by is not None:
            return False
        return not primary_entities_only or entry.entity_category is None

    # Add indirectly referenced by device
    selected.indirectly_referenced.update(
        entry.entity_id
        for device_id in selected.referenced_devices
        for entry in entities.get_entries_for_device_id(device_id)
        if _include_entry(entry)
    )

    # Find devices for targeted areas
    referenced_devices_by_area: set[str] = set()
    if selected.referenced_areas:
        for area_id in selected.referenced_areas:
            referenced_devices_by_area.update(
                device_entry.id
                for device_entry in dr.async_entries_for_area(dev_reg, area_id)
            )
    selected.referenced_devices.update(referenced_devices_by_area)

    # Add indirectly referenced by area
    selected.indirectly_referenced.update(
        entry.entity_id
        for area_id in selected.referenced_areas
        # The entity's area matches a targeted area
        for entry in entities.get_entries_for_area_id(area_id)
        if _include_entry(entry)
    )
    # Add indirectly referenced by area through device
    selected.indirectly_referenced.update(
        entry.entity_id
        for device_id in referenced_devices_by_area
        for entry in entities.get_entries_for_device_id(device_id)
        # The entity's device matches a device referenced by an area and the
        # entity has no explicitly set area.
        if _include_entry(entry) and not entry.area_id
    )

    return selected


_TARGET_ITEM_TYPES: tuple[tuple[str, str], ...] = (
    ("entity", TargetKey.ENTITY_ID),
    ("device", TargetKey.DEVICE_ID),
    ("area", TargetKey.AREA_ID),
    ("floor", TargetKey.FLOOR_ID),
    ("label", TargetKey.LABEL_ID),
)


@dataclasses.dataclass(slots=True)
class TargetItemEntities:
    """A single item of a target selection and the entities it resolves to."""

    type: str
    id: str
    entities: set[str]


@dataclasses.dataclass(slots=True)
class TargetIncludeEntities(TargetItemEntities):
    """An included item of a target selection and what it reaches."""

    # The areas and devices the item reaches on its way to its entities.
    referenced_areas: set[str] = dataclasses.field(default_factory=set)
    referenced_devices: set[str] = dataclasses.field(default_factory=set)


@dataclasses.dataclass(slots=True)
class ExcludeEffect:
    """What a single item of an exclude block takes out of a target selection."""

    type: str
    id: str
    # The entities it takes out of each included item.
    removed: list[TargetItemEntities] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(slots=True)
class TargetExplanation:
    """What the items of a target selection resolve to and the exclude takes out."""

    includes: list[TargetIncludeEntities]
    excludes: list[ExcludeEffect]


def _iter_target_items(
    target_selection: TargetSelection,
) -> list[tuple[str, str, TargetSelection]]:
    """Return each item of a target selection as a target selection of its own."""
    return [
        (item_type, item_id, TargetSelection({attr: [item_id]}))
        for item_type, attr in _TARGET_ITEM_TYPES
        for item_id in sorted(getattr(target_selection, f"{item_type}_ids"))
    ]


@callback
def async_explain_target(
    hass: HomeAssistant,
    target_selection: TargetSelection,
    expand_group: bool = True,
    *,
    primary_entities_only: bool = True,
) -> TargetExplanation:
    """Explain what each targeted item resolves to and what each exclude takes out.

    Items are resolved the same way as async_extract_referenced_entity_ids
    resolves the whole target selection, so the union of what is reported here
    is what the target selection resolves to. An exclude which takes nothing out
    of any item has no effect.
    """
    includes: list[TargetIncludeEntities] = []
    for item_type, item_id, selection in _iter_target_items(target_selection):
        if item_type == "entity" and item_id == ENTITY_MATCH_ALL:
            includes.append(
                TargetIncludeEntities(
                    item_type, item_id, set(hass.states.async_entity_ids())
                )
            )
            continue
        selected = _async_extract_referenced_entity_ids(
            hass,
            selection,
            expand_group,
            primary_entities_only=primary_entities_only,
        )
        includes.append(
            TargetIncludeEntities(
                item_type,
                item_id,
                selected.referenced | selected.indirectly_referenced,
                selected.referenced_areas,
                selected.referenced_devices,
            )
        )

    if target_selection.exclude is None:
        return TargetExplanation(includes, [])

    excludes: list[ExcludeEffect] = []
    for item_type, item_id, selection in _iter_target_items(target_selection.exclude):
        excluded = _async_extract_excluded(hass, selection, expand_group)
        excluded_entity_ids = excluded.referenced | excluded.indirectly_referenced
        effect = ExcludeEffect(item_type, item_id)
        for include in includes:
            if removed := include.entities & excluded_entity_ids:
                effect.removed.append(
                    TargetItemEntities(include.type, include.id, removed)
                )
        excludes.append(effect)

    return TargetExplanation(includes, excludes)


class TargetEntityChangeTracker(abc.ABC):
    """Helper class to manage entity change tracking for targets."""

    def __init__(
        self,
        hass: HomeAssistant,
        target_selection: TargetSelection,
        entity_filter: Callable[[set[str]], set[str]],
        *,
        primary_entities_only: bool = True,
    ) -> None:
        """Initialize the state change tracker."""
        self._hass = hass
        self._target_selection = target_selection
        self._entity_filter = entity_filter
        self._primary_entities_only = primary_entities_only

        self._registry_unsubs: list[CALLBACK_TYPE] = []

    async def async_setup(self) -> Callable[[], None]:
        """Set up the state change tracking."""
        self._setup_registry_listeners()
        self._handle_target_update()
        return self._unsubscribe

    @abc.abstractmethod
    @callback
    def _handle_entities_update(self, tracked_entities: set[str]) -> None:
        """Called when there's an update to tracked target entities."""

    @callback
    def _referenced_entities(self) -> set[str]:
        """Return the currently tracked, filtered entity ids."""
        selected = async_extract_referenced_entity_ids(
            self._hass,
            self._target_selection,
            expand_group=False,
            primary_entities_only=self._primary_entities_only,
        )
        return self._entity_filter(selected.referenced | selected.indirectly_referenced)

    @callback
    def _handle_target_update(self, event: Event[Any] | None = None) -> None:
        """Handle updates in the tracked targets."""
        self._handle_entities_update(self._referenced_entities())

    def _setup_registry_listeners(self) -> None:
        """Set up listeners for registry changes that require resubscription."""

        # Subscribe to registry updates that can change the entities to track:
        # - Entity registry: entity added/removed;
        #   entity labels changed; entity area changed.
        # - Device registry: device labels changed; device area changed;
        #   child device added/removed under a targeted parent.
        # - Area registry: area floor changed.
        #
        # We don't track other registries (like floor or label registries) because their
        # changes don't affect which entities are tracked.
        self._registry_unsubs = [
            self._hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._handle_target_update
            ),
            self._hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED, self._handle_target_update
            ),
            self._hass.bus.async_listen(
                ar.EVENT_AREA_REGISTRY_UPDATED, self._handle_target_update
            ),
        ]

    def _unsubscribe(self) -> None:
        """Unsubscribe from all events."""
        for registry_unsub in self._registry_unsubs:
            registry_unsub()
        self._registry_unsubs.clear()


class TargetStateChangeTracker(TargetEntityChangeTracker):
    """Helper class to manage state change tracking for targets."""

    def __init__(
        self,
        hass: HomeAssistant,
        target_selection: TargetSelection,
        action: Callable[[TargetStateChangedData], Any],
        entity_filter: Callable[[set[str]], set[str]],
        on_entities_update: Callable[
            [set[str], set[str], Mapping[str, State | None]],
            Coroutine[Any, Any, None] | None,
        ]
        | None = None,
        *,
        primary_entities_only: bool = True,
    ) -> None:
        """Initialize the state change tracker.

        `on_entities_update` may be a plain callback or a coroutine function.
        It is called with the added and removed entity ids and the states of
        all currently targeted entities; the states mapping is only valid during
        the synchronous call, so a coroutine must copy what it needs before awaiting.
        """
        super().__init__(
            hass,
            target_selection,
            entity_filter,
            primary_entities_only=primary_entities_only,
        )
        self._action = action
        self._on_entities_update = on_entities_update
        self._state_change_unsub: CALLBACK_TYPE | None = None
        self._tracked_entities: set[str] = set()
        self._tracked_entity_states: dict[str, State | None] = {}
        self._update_tasks: set[asyncio.Task[None]] = set()

    @override
    async def async_setup(self) -> Callable[[], None]:
        """Set up tracking, awaiting the update for the initial entity set.

        The initial update is awaited so that a coroutine `on_entities_update`
        (e.g. one that loads history) completes before setup returns.
        """
        self._setup_registry_listeners()
        entities = self._referenced_entities()
        if (coro := self._apply_entities_update(entities)) is not None:
            await coro
        return self._unsubscribe

    @callback
    @override
    def _handle_entities_update(self, tracked_entities: set[str]) -> None:
        """Handle a registry-driven change to the tracked entity set."""
        if (coro := self._apply_entities_update(tracked_entities)) is None:
            return
        # Tracked so it can be cancelled on unsubscribe.
        task = self._hass.async_create_background_task(
            coro, "Target entity tracker update"
        )
        self._update_tasks.add(task)
        task.add_done_callback(self._update_tasks.discard)

    def _apply_entities_update(
        self, tracked_entities: set[str]
    ) -> Coroutine[Any, Any, None] | None:
        """Resubscribe to state changes; return the update coroutine, if any."""
        previous_entities = self._tracked_entities
        self._tracked_entities = tracked_entities

        # Carry over the tracked states of still-tracked entities: they are
        # consistent with the already-dispatched event stream, while the live
        # state machine may be ahead of it. Only entities new to the view are
        # read from the live state machine.
        previous_states = self._tracked_entity_states
        tracked_entity_states = {
            entity_id: (
                previous_states[entity_id]
                if entity_id in previous_states
                else self._hass.states.get(entity_id)
            )
            for entity_id in tracked_entities
        }
        self._tracked_entity_states = tracked_entity_states

        result: Coroutine[Any, Any, None] | None = None
        if self._on_entities_update is not None:
            added = tracked_entities - previous_entities
            removed = previous_entities - tracked_entities
            if added or removed:
                result = self._on_entities_update(added, removed, tracked_entity_states)

        @callback
        def state_change_listener(event: Event[EventStateChangedData]) -> None:
            """Handle state change events."""
            if (entity_id := event.data["entity_id"]) not in tracked_entities:
                return
            tracked_entity_states[entity_id] = event.data["new_state"]
            self._action(
                TargetStateChangedData(event, tracked_entities, tracked_entity_states)
            )

        _LOGGER.debug("Tracking state changes for entities: %s", tracked_entities)
        # Subscribe before unsubscribing the previous listener: if this
        # tracker is the only subscriber, unsubscribing first tears down the
        # shared state change tracker, dropping events which have been fired
        # but not yet dispatched.
        previous_unsub = self._state_change_unsub
        self._state_change_unsub = async_track_state_change_event(
            self._hass, tracked_entities, state_change_listener
        )
        if previous_unsub:
            previous_unsub()
        return result

    @override
    def _unsubscribe(self) -> None:
        """Unsubscribe from all events."""
        super()._unsubscribe()
        if self._state_change_unsub:
            self._state_change_unsub()
            self._state_change_unsub = None
        for task in self._update_tasks:
            task.cancel()
        self._update_tasks.clear()


@callback
def async_track_target_mismatch(
    hass: HomeAssistant,
    target_selection: TargetSelection,
    entity_filter: Callable[[set[str]], set[str]],
    action: Callable[[set[str]], None],
) -> CALLBACK_TYPE:
    """Track directly targeted entities which exist but are dropped by the filter.

    `action` is called with the mismatched entity ids once when tracking starts,
    and again whenever they change. Entities reached through a device, area,
    floor or label are not reported: those targets are expected to contain
    entities the filter drops. Entities which don't exist are not reported either.

    The filter is rechecked on entity registry updates of the targeted
    entities, and when one of them appears, disappears or changes its device
    class or supported features. Device, area and label registry updates are
    not tracked, so an exclude which works through them is only reevaluated
    when one of the targeted entities changes.
    """
    candidates = target_selection.entity_ids - {ENTITY_MATCH_ALL}
    if target_selection.exclude is not None:
        candidates -= target_selection.exclude.entity_ids
    if not candidates:
        action(set())
        return async_noop

    ent_reg = er.async_get(hass)
    mismatched: set[str] = set()

    @callback
    def _mismatched_entities() -> set[str]:
        """Return the direct entity ids which exist but are dropped by the filter."""
        targeted = candidates - async_extract_excluded_entity_ids(
            hass, target_selection, expand_group=False
        )
        existing = {
            entity_id
            for entity_id in targeted
            if hass.states.get(entity_id) is not None
            or ent_reg.async_get(entity_id) is not None
        }
        return existing - entity_filter(existing)

    @callback
    def _update(_: Event[Any] | None = None) -> None:
        """Report the mismatched entities if they changed."""
        nonlocal mismatched
        if (new_mismatched := _mismatched_entities()) == mismatched:
            return
        mismatched = new_mismatched
        action(set(mismatched))

    @callback
    def _registry_event_filter(event_data: er.EventEntityRegistryUpdatedData) -> bool:
        """Return if the registry update is about a candidate entity."""
        return (
            event_data["entity_id"] in candidates
            or event_data.get("old_entity_id") in candidates
        )

    @callback
    def _state_changed(event: Event[EventStateChangedData]) -> None:
        """Recheck when an entity appears, disappears or changes what filters use."""
        old_state = event.data["old_state"]
        new_state = event.data["new_state"]
        if (
            old_state is None
            or new_state is None
            or any(
                old_state.attributes.get(attr) != new_state.attributes.get(attr)
                for attr in (
                    EntityStateAttribute.DEVICE_CLASS,
                    EntityStateAttribute.SUPPORTED_FEATURES,
                )
            )
        ):
            _update()

    mismatched = _mismatched_entities()
    action(set(mismatched))
    unsubs = [
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            _update,
            event_filter=_registry_event_filter,
        ),
        async_track_state_change_event(hass, candidates, _state_changed),
    ]

    @callback
    def _unsubscribe() -> None:
        """Stop tracking."""
        for unsub in unsubs:
            unsub()

    return _unsubscribe


async def async_track_target_selector_state_change_event(
    hass: HomeAssistant,
    target_selector_config: ConfigType,
    action: Callable[[TargetStateChangedData], Any],
    entity_filter: Callable[[set[str]], set[str]] = lambda x: x,
    on_entities_update: Callable[
        [set[str], set[str], Mapping[str, State | None]],
        Coroutine[Any, Any, None] | None,
    ]
    | None = None,
    *,
    primary_entities_only: bool = True,
) -> CALLBACK_TYPE:
    """Track state changes for entities in a target selector.

    Tracks entities referenced directly or indirectly.
    When `primary_entities_only` is True, indirect target
    expansion (via device, area, and floor) skips entities
    with an `entity_category` (config or diagnostic entities).

    `on_entities_update` is called with the added and removed entity ids and
    the states of all currently targeted entities. It may be a coroutine
    function; The states mapping is only valid during the synchronous call.
    """
    target_selection = TargetSelection(target_selector_config)
    if not target_selection.has_any_target:
        raise HomeAssistantError(
            "Target selector"
            f" {target_selector_config}"
            " does not have any selectors defined"
        )
    tracker = TargetStateChangeTracker(
        hass,
        target_selection,
        action,
        entity_filter,
        on_entities_update,
        primary_entities_only=primary_entities_only,
    )
    return await tracker.async_setup()
