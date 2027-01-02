"""Map MySensors children and their values to Home Assistant entities."""

from collections import defaultdict
import logging

from mysensors import Message
from mysensors.sensor import ChildSensor

from homeassistant.const import Platform
from homeassistant.core import callback

from .const import CHILD_CALLBACK
from .cover import DISCOVERY_SCHEMAS as COVER_SCHEMAS
from .models import (
    MySensorsConfigEntry,
    MySensorsDiscoveredChild,
    MySensorsDiscoverySchema,
    MySensorsEntityInfo,
)

_LOGGER = logging.getLogger(__name__)

# The platforms that are not here yet use the type tables in const.py.
DISCOVERY_SCHEMAS: dict[Platform, list[MySensorsDiscoverySchema]] = {
    Platform.COVER: COVER_SCHEMAS,
}
SUPPORTED_CHILD_TYPES = {
    child_type
    for schemas in DISCOVERY_SCHEMAS.values()
    for schema in schemas
    for child_type in schema.child_types
}


@callback
def async_handle_child_value(entry: MySensorsConfigEntry, msg: Message) -> set[str]:
    """Discover new entities after a set message.

    Return the signals that update the known entities.
    """
    child = msg.gateway.sensors[msg.node_id].children[msg.child_id]
    if child.type not in SUPPORTED_CHILD_TYPES:
        return set()

    new_entities = async_discover_child(entry, msg.node_id, child)

    discovered_child = entry.runtime_data.discovered_children[msg.node_id][child.id]
    platform_value_types: defaultdict[Platform, set[int]] = defaultdict(set)
    for entity_info in discovered_child.entities:
        platform_value_types[entity_info.schema.platform].add(entity_info.value_type)

    signal_value_types: set[int] = set()
    for value_types in platform_value_types.values():
        # Without an entity for the value, it can be an extra value of any entity.
        signal_value_types |= value_types & {msg.sub_type} or value_types
    # A new entity reads the values when it is added.
    signal_value_types -= {entity_info.value_type for entity_info in new_entities}

    return {
        CHILD_CALLBACK.format(entry.entry_id, msg.node_id, child.id, value_type)
        for value_type in signal_value_types
    }


@callback
def async_discover_child(
    entry: MySensorsConfigEntry, node_id: int, child: ChildSensor
) -> list[MySensorsEntityInfo]:
    """Add the entities that are new for a child, and return their info."""
    if child.type not in SUPPORTED_CHILD_TYPES:
        return []

    discovered_child = entry.runtime_data.discovered_children[node_id].setdefault(
        child.id, MySensorsDiscoveredChild()
    )
    if discovered_child.value_types == child.values.keys():
        # Only a new value type can give a new entity.
        return []

    new_entities = _find_new_entities(child, discovered_child)

    for entity_info in new_entities:
        schema = entity_info.schema
        _LOGGER.debug(
            "Adding %s entity for node %s child %s value type %s",
            schema.platform,
            node_id,
            child.id,
            entity_info.value_type,
        )
        entry.runtime_data.add_entities[schema.platform](
            [schema.entity_class(entry, node_id, child.id, entity_info.value_type)]
        )

    discovered_child.entities.extend(new_entities)
    discovered_child.value_types = set(child.values)
    return new_entities


@callback
def _find_new_entities(
    child: ChildSensor, discovered_child: MySensorsDiscoveredChild
) -> list[MySensorsEntityInfo]:
    """Match a child against the schemas and return the info of its new entities."""
    new_entities: list[MySensorsEntityInfo] = []
    for schemas in DISCOVERY_SCHEMAS.values():
        for schema in schemas:
            if child.type not in schema.child_types or any(
                entity_info.schema is schema
                for entity_info in discovered_child.entities
            ):
                continue
            value_type = next(
                (
                    value_type
                    for value_type in schema.primary_value_types
                    if value_type in child.values
                ),
                None,
            )
            if value_type is None:
                continue
            new_entities.append(
                MySensorsEntityInfo(schema=schema, value_type=value_type)
            )
    return new_entities
