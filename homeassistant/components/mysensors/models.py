"""Models for the MySensors integration."""

from asyncio import Task
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from mysensors import BaseAsyncGateway

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DevId

if TYPE_CHECKING:
    from .entity import MySensorsChildEntity

type MySensorsConfigEntry = ConfigEntry[MySensorsData]


@dataclass(frozen=True, kw_only=True)
class MySensorsDiscoverySchema:
    """MySensors discovery schema.

    The child and its values must match these conditions to give an entity.
    """

    platform: Platform
    entity_class: type[MySensorsChildEntity]

    # The child type must be one of these.
    child_types: frozenset[int]

    # The child must have a value for one of these. More than one means
    # different ways to report the same state, in order of preference.
    primary_value_types: tuple[int, ...]

    # The child must also have a value for all of these.
    required_value_types: frozenset[int] = frozenset()

    # Only for the platforms that describe their entities.
    entity_description: EntityDescription | None = None


@dataclass(frozen=True, kw_only=True)
class MySensorsEntityInfo:
    """Info about an entity discovered for a child."""

    schema: MySensorsDiscoverySchema

    # The primary value type that identifies the entity.
    value_type: int


@dataclass
class MySensorsDiscoveredChild:
    """The result of the last discovery of a child."""

    value_types: set[int] = field(default_factory=set)
    entities: list[MySensorsEntityInfo] = field(default_factory=list)


@dataclass
class MySensorsData:
    """Runtime data for a MySensors gateway."""

    gateway: BaseAsyncGateway
    discovered_nodes: set[int] = field(default_factory=set)
    discovered_dev_ids: defaultdict[Platform, set[DevId]] = field(
        default_factory=lambda: defaultdict(set)
    )
    # Discovered children by node id and child id.
    discovered_children: defaultdict[int, dict[int, MySensorsDiscoveredChild]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    add_entities: dict[Platform, AddConfigEntryEntitiesCallback] = field(
        default_factory=dict
    )
    gateway_start_task: Task[None] | None = None
