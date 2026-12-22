"""Rules that decide which entities Apple Home shares through a bridge."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
import json
from typing import Any, Self

import probatio

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State, callback, split_entity_id
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_EXCLUDE_ENTITY_GLOBS,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
    CONF_INCLUDE_ENTITY_GLOBS,
    FILTER_SCHEMA,
    EntityFilter,
)

from .accessories import get_accessory_type
from .const import (
    CONF_EXCLUDE_ACCESSORY_MODE,
    CONF_FILTER,
    DEFAULT_SHARED_DOMAINS,
    MAX_DEVICES,
    SHARED_DOMAINS,
)
from .util import (
    entity_needs_accessory_mode,
    get_media_player_features,
    state_needs_accessory_mode,
)

ATTR_DOMAINS = "domains"
ATTR_WHERE = "where"
ATTR_AREAS = "areas"
ATTR_FLOORS = "floors"
ATTR_LABELS = "labels"
ATTR_ALWAYS = "always"
ATTR_NEVER = "never"
ATTR_ALWAYS_GLOBS = "always_globs"
ATTR_NEVER_GLOBS = "never_globs"


RULES_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DOMAINS, default=None): probatio.Any(
            None, [probatio.In(SHARED_DOMAINS)]
        ),
        probatio.Optional(ATTR_WHERE, default=None): probatio.Any(
            None,
            {
                probatio.Optional(ATTR_AREAS, default=[]): [str],
                probatio.Optional(ATTR_FLOORS, default=[]): [str],
                probatio.Optional(ATTR_LABELS, default=[]): [str],
            },
        ),
        probatio.Optional(ATTR_ALWAYS, default=[]): [cv.entity_id],
        probatio.Optional(ATTR_NEVER, default=[]): [cv.entity_id],
        probatio.Optional(ATTR_ALWAYS_GLOBS, default=[]): [str],
        probatio.Optional(ATTR_NEVER_GLOBS, default=[]): [str],
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Rules:
    """What a bridge, or Apple Home as a whole, shares.

    `domains` None means the default domains, `areas` None the whole home.
    Exceptions win over domains and places.
    """

    domains: frozenset[str] | None = None
    areas: frozenset[str] | None = None
    floors: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()
    always: tuple[str, ...] = ()
    never: tuple[str, ...] = ()
    always_globs: tuple[str, ...] = ()
    never_globs: tuple[str, ...] = ()
    _exceptions: EntityFilter = field(init=False, compare=False, repr=False)
    _always: frozenset[str] = field(init=False, compare=False, repr=False)
    _never: frozenset[str] = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        """Compile the exceptions once."""
        object.__setattr__(self, "_always", frozenset(self.always))
        object.__setattr__(self, "_never", frozenset(self.never))
        object.__setattr__(
            self,
            "_exceptions",
            EntityFilter(
                {
                    CONF_INCLUDE_DOMAINS: [],
                    CONF_EXCLUDE_DOMAINS: [],
                    CONF_INCLUDE_ENTITIES: list(self.always),
                    CONF_EXCLUDE_ENTITIES: list(self.never),
                    CONF_INCLUDE_ENTITY_GLOBS: list(self.always_globs),
                    CONF_EXCLUDE_ENTITY_GLOBS: list(self.never_globs),
                }
            ),
        )

    @classmethod
    def empty(cls) -> Self:
        """Return rules that share nothing."""
        return cls(domains=frozenset())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Create rules from their stored or websocket form."""
        data = RULES_SCHEMA(dict(data))
        where = data[ATTR_WHERE]
        return cls(
            domains=None
            if data[ATTR_DOMAINS] is None
            else frozenset(data[ATTR_DOMAINS]),
            areas=None if where is None else frozenset(where[ATTR_AREAS]),
            floors=frozenset() if where is None else frozenset(where[ATTR_FLOORS]),
            labels=frozenset() if where is None else frozenset(where[ATTR_LABELS]),
            always=tuple(dict.fromkeys(data[ATTR_ALWAYS])),
            never=tuple(dict.fromkeys(data[ATTR_NEVER])),
            always_globs=tuple(dict.fromkeys(data[ATTR_ALWAYS_GLOBS])),
            never_globs=tuple(dict.fromkeys(data[ATTR_NEVER_GLOBS])),
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the rules in their stored and websocket form."""
        return {
            ATTR_DOMAINS: None if self.domains is None else sorted(self.domains),
            ATTR_WHERE: None
            if self.areas is None
            else {
                ATTR_AREAS: sorted(self.areas),
                ATTR_FLOORS: sorted(self.floors),
                ATTR_LABELS: sorted(self.labels),
            },
            ATTR_ALWAYS: list(self.always),
            ATTR_NEVER: list(self.never),
            ATTR_ALWAYS_GLOBS: list(self.always_globs),
            ATTR_NEVER_GLOBS: list(self.never_globs),
        }

    @property
    def effective_domains(self) -> frozenset[str]:
        """Return the domains that are turned on."""
        return DEFAULT_SHARED_DOMAINS if self.domains is None else self.domains

    def with_always(self, entity_ids: Iterable[str]) -> Self:
        """Return the rules with entities that are always shared."""
        added = dict.fromkeys(entity_ids)
        return replace(
            self,
            always=tuple(dict.fromkeys([*self.always, *added])),
            never=tuple(e for e in self.never if e not in added),
        )

    def with_never(self, entity_ids: Iterable[str]) -> Self:
        """Return the rules with entities that are never shared."""
        added = dict.fromkeys(entity_ids)
        return replace(
            self,
            always=tuple(e for e in self.always if e not in added),
            never=tuple(dict.fromkeys([*self.never, *added])),
        )

    def without_exception(self, entity_id: str) -> Self:
        """Return the rules without an exception for an entity."""
        return replace(
            self,
            always=tuple(e for e in self.always if e != entity_id),
            never=tuple(e for e in self.never if e != entity_id),
        )

    def with_renamed(self, old_entity_id: str, new_entity_id: str) -> Self:
        """Return the rules with the exceptions of a renamed entity moved."""
        return replace(
            self,
            always=tuple(
                new_entity_id if e == old_entity_id else e for e in self.always
            ),
            never=tuple(new_entity_id if e == old_entity_id else e for e in self.never),
        )

    def names_always(self, entity_id: str) -> bool:
        """Return if an always exception names the entity itself."""
        return entity_id in self._always

    def names_never(self, entity_id: str) -> bool:
        """Return if a never exception names the entity itself."""
        return entity_id in self._never

    def always_matches(self, entity_id: str) -> bool:
        """Return if an exception always shares the entity."""
        return self._exceptions.explicitly_included(entity_id)

    def never_matches(self, entity_id: str) -> bool:
        """Return if an exception never shares the entity."""
        return self._exceptions.explicitly_excluded(entity_id)

    def never_shares(self, entity_id: str) -> bool:
        """Return if the exceptions keep the entity off, as the matcher weighs them.

        A named exception wins over a pattern.
        """
        return self.names_never(entity_id) or (
            not self.names_always(entity_id) and self.never_matches(entity_id)
        )


@callback
def async_state_is_bridgeable(state: State) -> bool:
    """Return if HomeKit has an accessory type for the state."""
    # Checked first since the type lookup logs an error for these; TVs,
    # receivers and projectors need no features
    if (
        state.domain == MEDIA_PLAYER_DOMAIN
        and not state_needs_accessory_mode(state)
        and not get_media_player_features(state)
    ):
        return False
    return get_accessory_type(state, {}) is not None


def entry_is_hidden(entry: er.RegistryEntry | None) -> bool:
    """Return if an entity is a config or diagnostic entity, or hidden."""
    return entry is not None and (
        entry.entity_category is not None or entry.hidden_by is not None
    )


class LocationLookup:
    """Resolve the area, floor and labels of entities."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the lookup."""
        self._hass = hass
        self._ent_reg = er.async_get(hass)
        self._dev_reg = dr.async_get(hass)
        self._area_reg = ar.async_get(hass)
        # One lookup serves one pass, in which manual mode asks once per bridge
        self._places: dict[str, tuple[str | None, str | None]] = {}
        self._labels: dict[str, set[str]] = {}

    def entry(self, entity_id: str) -> er.RegistryEntry | None:
        """Return the registry entry of an entity."""
        return self._ent_reg.async_get(entity_id)

    def registry_entries(self) -> Iterable[er.RegistryEntry]:
        """Return every entity in the registry."""
        return self._ent_reg.entities.values()

    def area_and_floor(
        self, entry: er.RegistryEntry | None
    ) -> tuple[str | None, str | None]:
        """Return the area and floor of an entity."""
        if entry is None:
            return None, None
        if (place := self._places.get(entry.entity_id)) is not None:
            return place
        if (area_id := er.async_get_effective_area_id(self._hass, entry)) is None:
            place = None, None
        else:
            area = self._area_reg.async_get_area(area_id)
            place = area_id, area.floor_id if area else None
        self._places[entry.entity_id] = place
        return place

    def labels(self, entry: er.RegistryEntry | None) -> set[str]:
        """Return the labels of an entity and of its device."""
        if entry is None:
            return set()
        if (labels := self._labels.get(entry.entity_id)) is not None:
            return labels
        labels = set(entry.labels)
        if entry.device_id and (device := self._dev_reg.async_get(entry.device_id)):
            labels |= device.labels
        self._labels[entry.entity_id] = labels
        return labels


def _rules_pick(rules: Rules, entity_id: str, lookup: LocationLookup) -> bool:
    """Return if the domains and places of the rules take an entity."""
    if split_entity_id(entity_id)[0] not in rules.effective_domains:
        return False
    entry = lookup.entry(entity_id)
    if entry_is_hidden(entry):
        return False
    if rules.areas is None:
        return True
    area_id, floor_id = lookup.area_and_floor(entry)
    return (
        area_id in rules.areas
        or floor_id in rules.floors
        or bool(lookup.labels(entry) & rules.labels)
    )


@callback
def async_match_entity(rules: Rules, entity_id: str, lookup: LocationLookup) -> bool:
    """Return if what the rules say takes an entity, whatever its state."""
    if rules.names_never(entity_id):
        return False
    return rules.names_always(entity_id) or (
        not rules.never_matches(entity_id)
        and (rules.always_matches(entity_id) or _rules_pick(rules, entity_id, lookup))
    )


@callback
def async_match_state(
    rules: Rules, state: State, lookup: LocationLookup, *, by_state: bool = True
) -> bool:
    """Return if the rules share a state.

    Without by_state, only what the rules say counts, not what the state
    tells about the entity, like whether HomeKit supports it.
    """
    entity_id = state.entity_id
    if not async_match_entity(rules, entity_id, lookup):
        return False
    if not by_state:
        return True
    # An exception keeps a TV, camera or lock on a bridge it was already on
    if not rules.names_always(entity_id) and state_needs_accessory_mode(state):
        return False
    # The accessory type lookup is the costly check, so it runs last
    return async_state_is_bridgeable(state)


@callback
def async_matching_states(hass: HomeAssistant, rules: Rules) -> set[str]:
    """Return the entities the rules share."""
    lookup = LocationLookup(hass)
    return {
        state.entity_id
        for state in hass.states.async_all()
        if async_match_state(rules, state, lookup)
    }


@dataclass(slots=True, frozen=True)
class Preview:
    """What a change of the rules does."""

    # Entities the rules pick, also those that wait for room on a bridge
    added: list[str]
    no_longer_matching: list[str]
    # Paired entities that move to another bridge, and bridges that go away
    moved: list[str] = field(default_factory=list)
    removed_bridges: list[str] = field(default_factory=list)
    # What other bridges share that the main bridge's rules don't
    exceptions: list[str] = field(default_factory=list)
    # Entities also shared by another bridge, whose extra copy goes away
    removed_duplicates: list[str] = field(default_factory=list)
    # Buttons and doorbells that move to another bridge
    moved_devices: list[str] = field(default_factory=list)

    def token(self, *scope: Any) -> str:
        """Return what the preview shows, and where, as a token to tell it changed."""
        shown = json.dumps([asdict(self), scope], sort_keys=True)
        return sha256(shown.encode()).hexdigest()


@callback
def async_preview_rules(
    hass: HomeAssistant,
    rules: Rules,
    current: Rules,
    bridges: Mapping[str, list[str]],
    scope: Collection[str],
    accessories: Collection[str],
) -> Preview:
    """Return what replacing the current rules of the bridges in scope would do.

    Entities on any bridge, or paired on their own, are never added again.
    Ones the current rules already don't share are left to the repair.
    """
    lookup = LocationLookup(hass)
    states = {state.entity_id: state for state in hass.states.async_all()}
    no_longer = {
        entity_id
        for entry_id in scope
        for entity_id in bridges[entry_id]
        # One unavailable can look unsupported, so only the rules judge it
        if (state := states.get(entity_id)) is not None
        and async_match_state(
            current, state, lookup, by_state=state.state != STATE_UNAVAILABLE
        )
        and not async_match_state(
            rules, state, lookup, by_state=state.state != STATE_UNAVAILABLE
        )
    }
    assigned = {entity_id for entities in bridges.values() for entity_id in entities}
    added = [
        entity_id
        for entity_id, state in states.items()
        if entity_id not in assigned
        and entity_id not in accessories
        and async_match_state(rules, state, lookup)
    ]
    return Preview(sorted(added), sorted(no_longer))


@callback
def async_merge_exceptions(
    hass: HomeAssistant,
    rules: Rules,
    other_rules: Iterable[Rules],
    bridges: Mapping[str, list[str]],
    accessories: Collection[str],
) -> list[str]:
    """Return what the bridges share, or the other rules pick, that the rules don't.

    Merging the bridges keeps these shared as exceptions, so nothing leaves
    Apple Home.
    """
    lookup = LocationLookup(hass)
    bridged = {entity_id for entities in bridges.values() for entity_id in entities}
    candidates = set(bridged)
    for other in other_rules:
        candidates |= async_matching_states(hass, other)
    # One a bridge shares stays shared, also when it is paired on its own too
    exceptions: list[str] = []
    for entity_id in candidates.difference(set(accessories) - bridged):
        if (state := hass.states.get(entity_id)) is None:
            # Not loaded yet, so nothing tells if the rules pick it
            if lookup.entry(entity_id) is not None:
                exceptions.append(entity_id)
        elif not async_match_state(rules, state, lookup):
            exceptions.append(entity_id)
    return sorted(exceptions)


def rules_from_filter(entity_filter: Mapping[str, list[str]]) -> Rules:
    """Convert a legacy include and exclude filter into rules."""
    include_domains = entity_filter.get(CONF_INCLUDE_DOMAINS, [])
    exclude_domains = entity_filter.get(CONF_EXCLUDE_DOMAINS, [])
    include_entities = entity_filter.get(CONF_INCLUDE_ENTITIES, [])
    include_globs = entity_filter.get(CONF_INCLUDE_ENTITY_GLOBS, [])
    exclude_globs = entity_filter.get(CONF_EXCLUDE_ENTITY_GLOBS, [])
    # The cases of the legacy filter: included domains or patterns ignore the
    # excluded domains, excluded ones alone share every other domain, and
    # included entities alone share only those
    if include_domains or include_globs:
        domains = set(include_domains)
    elif exclude_domains or exclude_globs or not include_entities:
        domains = set(SHARED_DOMAINS).difference(exclude_domains)
    else:
        domains = set()
    return Rules(
        domains=frozenset(domains.intersection(SHARED_DOMAINS)),
        always=tuple(include_entities),
        # An entity the filter includes by name wins over excluding it
        never=tuple(
            entity_id
            for entity_id in entity_filter.get(CONF_EXCLUDE_ENTITIES, [])
            if entity_id not in include_entities
        ),
        always_globs=tuple(include_globs),
        never_globs=tuple(exclude_globs),
    )


def legacy_filter_shares(
    entity_filter: EntityFilter, entity_id: str, entry: er.RegistryEntry | None
) -> bool:
    """Return if a legacy filter shares an entity; hidden ones only when named."""
    return entity_filter(entity_id) and (
        not entry_is_hidden(entry) or entity_filter.explicitly_included(entity_id)
    )


@callback
def async_rules_from_legacy_config(
    hass: HomeAssistant,
    config: Mapping[str, Any],
    paired: Collection[str] = (),
    capacity: int | None = None,
) -> tuple[Rules, list[str]]:
    """Convert a bridge's legacy filter into rules that share exactly the same.

    Returns the rules and the entities the filter shares right now, which
    the rules keep as exceptions where they would otherwise differ. The
    paired entities, which the bridge had accessories for, also those with
    no state yet, keep their places, so new ones over the limit wait. The
    limit is `capacity`, which leaves out the bridge's buttons and doorbells.
    """
    if capacity is None:
        capacity = MAX_DEVICES - 1
    entity_filter = FILTER_SCHEMA(config.get(CONF_FILTER, {}))
    exclude_accessory_mode = config.get(CONF_EXCLUDE_ACCESSORY_MODE, False)
    lookup = LocationLookup(hass)
    unloaded = [entity_id for entity_id in paired if hass.states.get(entity_id) is None]
    shared = [entity_id for entity_id in unloaded if lookup.entry(entity_id)]
    # Known only by an accessory ID it once had, it may be gone, so the paired
    # ones that are there go first
    unknown = [entity_id for entity_id in unloaded if not lookup.entry(entity_id)]
    over_limit: set[str] = set()
    paired_set = set(paired)
    states = sorted(
        hass.states.async_all(), key=lambda state: state.entity_id not in paired_set
    )
    for state in states:
        entity_id = state.entity_id
        # After the paired ones that are there, still before new ones
        if unknown and entity_id not in paired_set:
            shared.extend(unknown[: max(0, MAX_DEVICES - 1 - len(shared))])
            unknown = []
        if not legacy_filter_shares(entity_filter, entity_id, lookup.entry(entity_id)):
            continue
        # One it paired stays, also while it is unavailable and looks unsupported
        if entity_id not in paired_set and not async_state_is_bridgeable(state):
            continue
        if exclude_accessory_mode and state_needs_accessory_mode(state):
            continue
        if len(shared) >= (MAX_DEVICES - 1 if entity_id in paired_set else capacity):
            over_limit.add(entity_id)
            continue
        shared.append(entity_id)
    shared.extend(unknown[: max(0, MAX_DEVICES - 1 - len(shared))])
    # A TV, camera or lock not loaded yet joins at the next start, as before;
    # the rules only keep one on a bridge as an exception
    if not exclude_accessory_mode:
        shared_set = set(shared)
        for entry in lookup.registry_entries():
            entity_id = entry.entity_id
            if (
                entity_id in shared_set
                or entry.disabled_by is not None
                or hass.states.get(entity_id) is not None
                or not entity_needs_accessory_mode(entry)
                or not legacy_filter_shares(entity_filter, entity_id, entry)
            ):
                continue
            if len(shared) >= capacity:
                over_limit.add(entity_id)
                continue
            shared.append(entity_id)

    rules = rules_from_filter(config.get(CONF_FILTER, {}))
    shared_set = set(shared)
    matched = async_matching_states(hass, rules)
    rules = rules.with_always(
        entity_id for entity_id in shared if entity_id not in matched
    ).with_never(sorted(matched - shared_set - over_limit))
    if exclude_accessory_mode:
        # A TV, camera or lock it names that is not there yet never joined
        # the bridge, so it is suggested to pair on its own instead
        rules = rules.with_never(
            [
                entity_id
                for entity_id in rules.always
                if entity_id not in shared_set
                and hass.states.get(entity_id) is None
                and (
                    entity_needs_accessory_mode(registry_entry)
                    if (registry_entry := lookup.entry(entity_id))
                    else split_entity_id(entity_id)[0] in (CAMERA_DOMAIN, LOCK_DOMAIN)
                )
            ]
        )
    return rules, shared
