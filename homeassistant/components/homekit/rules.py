"""Rules that decide which entities Apple Home shares through a bridge."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from typing import Any, Self

import probatio

from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.core import HomeAssistant, State, callback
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
from .const import CONF_EXCLUDE_ACCESSORY_MODE, CONF_FILTER, MAX_DEVICES
from .share_types import (
    DEFAULT_SHARE_TYPES,
    SHARE_TYPE_DOMAINS,
    ShareTypeId,
    share_type_domains,
    share_types_for_domains,
    state_share_type,
)
from .util import get_media_player_features, state_needs_accessory_mode

ATTR_TYPES = "types"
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
        probatio.Optional(ATTR_TYPES, default=None): probatio.Any(
            None, [probatio.Coerce(ShareTypeId)]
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

    `types` None means the default types, `areas` None the whole home.
    Exceptions win over types and places.
    """

    types: frozenset[str] | None = None
    areas: frozenset[str] | None = None
    floors: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()
    always: tuple[str, ...] = ()
    never: tuple[str, ...] = ()
    always_globs: tuple[str, ...] = ()
    never_globs: tuple[str, ...] = ()
    _exceptions: EntityFilter = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        """Compile the exceptions once."""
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
        return cls(types=frozenset())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Create rules from their stored or websocket form."""
        data = RULES_SCHEMA(dict(data))
        where = data[ATTR_WHERE]
        return cls(
            types=None if data[ATTR_TYPES] is None else frozenset(data[ATTR_TYPES]),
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
            ATTR_TYPES: None if self.types is None else sorted(self.types),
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
    def effective_types(self) -> frozenset[str]:
        """Return the types that are turned on."""
        return DEFAULT_SHARE_TYPES if self.types is None else self.types

    def with_always(self, entity_ids: Iterable[str]) -> Self:
        """Return the rules with entities that are always shared."""
        entity_ids = list(entity_ids)
        return replace(
            self,
            always=tuple(dict.fromkeys([*self.always, *entity_ids])),
            never=tuple(e for e in self.never if e not in entity_ids),
        )

    def with_never(self, entity_ids: Iterable[str]) -> Self:
        """Return the rules with entities that are never shared."""
        entity_ids = list(entity_ids)
        return replace(
            self,
            always=tuple(e for e in self.always if e not in entity_ids),
            never=tuple(dict.fromkeys([*self.never, *entity_ids])),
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

    def always_matches(self, entity_id: str) -> bool:
        """Return if an exception always shares the entity."""
        return self._exceptions.explicitly_included(entity_id)

    def never_matches(self, entity_id: str) -> bool:
        """Return if an exception never shares the entity."""
        return self._exceptions.explicitly_excluded(entity_id)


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

    def entry(self, entity_id: str) -> er.RegistryEntry | None:
        """Return the registry entry of an entity."""
        return self._ent_reg.async_get(entity_id)

    def area_and_floor(
        self, entry: er.RegistryEntry | None
    ) -> tuple[str | None, str | None]:
        """Return the area and floor of an entity."""
        if entry is None:
            return None, None
        if (area_id := er.async_get_effective_area_id(self._hass, entry)) is None:
            return None, None
        area = self._area_reg.async_get_area(area_id)
        return area_id, area.floor_id if area else None

    def labels(self, entry: er.RegistryEntry | None) -> set[str]:
        """Return the labels of an entity and of its device."""
        if entry is None:
            return set()
        labels = set(entry.labels)
        if entry.device_id and (device := self._dev_reg.async_get(entry.device_id)):
            labels |= device.labels
        return labels


def _rules_pick(rules: Rules, state: State, lookup: LocationLookup) -> bool:
    """Return if the types and places of the rules take a state."""
    if state_share_type(state) not in rules.effective_types:
        return False
    entry = lookup.entry(state.entity_id)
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
def async_match_state(rules: Rules, state: State, lookup: LocationLookup) -> bool:
    """Return if the rules share a state."""
    entity_id = state.entity_id
    if entity_id in rules.never:
        return False
    # An exception keeps a TV, camera or lock on a bridge it was already on
    if entity_id not in rules.always and (
        state_needs_accessory_mode(state)
        or rules.never_matches(entity_id)
        or not (rules.always_matches(entity_id) or _rules_pick(rules, state, lookup))
    ):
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

    added: list[str]
    no_longer_matching: list[str]
    # Paired entities that move to another bridge, and bridges that go away
    moved: list[str] = field(default_factory=list)
    removed_bridges: list[str] = field(default_factory=list)
    # What other bridges share that the main bridge's rules don't
    exceptions: list[str] = field(default_factory=list)
    # Entities also shared by another bridge, whose extra copy goes away
    removed_duplicates: list[str] = field(default_factory=list)


@callback
def async_preview_rules(
    hass: HomeAssistant,
    rules: Rules,
    bridges: Mapping[str, list[str]],
    scope: Collection[str],
    accessories: Collection[str],
) -> Preview:
    """Return what applying the rules to the bridges in scope would do.

    Entities on any bridge, or paired on their own, are never added again.
    """
    lookup = LocationLookup(hass)
    states = {state.entity_id: state for state in hass.states.async_all()}
    no_longer = {
        entity_id
        for entry_id in scope
        for entity_id in bridges[entry_id]
        if (state := states.get(entity_id)) is not None
        and not async_match_state(rules, state, lookup)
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
    candidates = {entity_id for entities in bridges.values() for entity_id in entities}
    for other in other_rules:
        candidates |= async_matching_states(hass, other)
    exceptions: list[str] = []
    for entity_id in candidates.difference(accessories):
        if (state := hass.states.get(entity_id)) is None:
            # Not loaded yet, so nothing tells if the rules pick it
            if lookup.entry(entity_id) is not None:
                exceptions.append(entity_id)
        elif not async_match_state(rules, state, lookup):
            exceptions.append(entity_id)
    return sorted(exceptions)


def _glob_may_match_domain(glob: str, domain: str) -> bool:
    """Return if an entity glob may match entities of a domain."""
    # Without a dot, a wildcard may cover the domain and the dot alike
    domain_glob, dot, _ = glob.partition(".")
    return not dot or fnmatchcase(domain, domain_glob)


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
        domains = set(SHARE_TYPE_DOMAINS).difference(exclude_domains)
    else:
        domains = set()
    types = share_types_for_domains(domains)
    # Types are wider than domains, so the domains the filter left out stay
    # out, unless an include pattern may pick them
    left_out = sorted(
        domain
        for domain in share_type_domains(types)
        if domain not in domains
        and not any(_glob_may_match_domain(glob, domain) for glob in include_globs)
    )
    return Rules(
        types=types,
        always=tuple(include_entities),
        # An entity the filter includes by name wins over excluding it
        never=tuple(
            entity_id
            for entity_id in entity_filter.get(CONF_EXCLUDE_ENTITIES, [])
            if entity_id not in include_entities
        ),
        always_globs=tuple(include_globs),
        never_globs=(
            *exclude_globs,
            *(f"{domain}.*" for domain in left_out),
        ),
    )


@callback
def async_rules_from_legacy_config(
    hass: HomeAssistant, config: Mapping[str, Any]
) -> tuple[Rules, list[str]]:
    """Convert a bridge's legacy filter into rules that share exactly the same.

    Returns the rules and the entities the filter shares right now, which
    the rules keep as exceptions where they would otherwise differ.
    """
    entity_filter = FILTER_SCHEMA(config.get(CONF_FILTER, {}))
    exclude_accessory_mode = config.get(CONF_EXCLUDE_ACCESSORY_MODE, False)
    lookup = LocationLookup(hass)
    shared: list[str] = []
    over_limit: set[str] = set()
    for state in hass.states.async_all():
        entity_id = state.entity_id
        if not entity_filter(entity_id) or not async_state_is_bridgeable(state):
            continue
        if entry_is_hidden(
            lookup.entry(entity_id)
        ) and not entity_filter.explicitly_included(entity_id):
            continue
        if exclude_accessory_mode and state_needs_accessory_mode(state):
            continue
        if len(shared) >= MAX_DEVICES - 1:
            over_limit.add(entity_id)
            continue
        shared.append(entity_id)

    rules = rules_from_filter(config.get(CONF_FILTER, {}))
    shared_set = set(shared)
    matched = {
        state.entity_id
        for state in hass.states.async_all()
        if async_match_state(rules, state, lookup)
    }
    rules = rules.with_always(
        entity_id for entity_id in shared if entity_id not in matched
    ).with_never(sorted(matched - shared_set - over_limit))
    return rules, shared
