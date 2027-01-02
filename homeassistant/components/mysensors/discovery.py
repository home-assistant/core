"""Map MySensors children and their values to Home Assistant entities."""

from collections import defaultdict
import logging

from mysensors import Message
from mysensors.sensor import ChildSensor

from homeassistant.const import Platform
from homeassistant.core import callback

from .binary_sensor import DISCOVERY_SCHEMAS as BINARY_SENSOR_SCHEMAS
from .climate import DISCOVERY_SCHEMAS as CLIMATE_SCHEMAS
from .const import CHILD_CALLBACK
from .cover import DISCOVERY_SCHEMAS as COVER_SCHEMAS
from .device_tracker import DISCOVERY_SCHEMAS as DEVICE_TRACKER_SCHEMAS
from .light import DISCOVERY_SCHEMAS as LIGHT_SCHEMAS
from .models import (
    MySensorsConfigEntry,
    MySensorsDiscoveredChild,
    MySensorsDiscoverySchema,
    MySensorsEntityInfo,
)
from .remote import DISCOVERY_SCHEMAS as REMOTE_SCHEMAS
from .sensor import DISCOVERY_SCHEMAS as SENSOR_SCHEMAS
from .switch import DISCOVERY_SCHEMAS as SWITCH_SCHEMAS
from .text import DISCOVERY_SCHEMAS as TEXT_SCHEMAS

_LOGGER = logging.getLogger(__name__)

DISCOVERY_SCHEMAS: dict[Platform, list[MySensorsDiscoverySchema]] = {
    Platform.BINARY_SENSOR: BINARY_SENSOR_SCHEMAS,
    Platform.CLIMATE: CLIMATE_SCHEMAS,
    Platform.COVER: COVER_SCHEMAS,
    Platform.DEVICE_TRACKER: DEVICE_TRACKER_SCHEMAS,
    Platform.LIGHT: LIGHT_SCHEMAS,
    Platform.REMOTE: REMOTE_SCHEMAS,
    Platform.SENSOR: SENSOR_SCHEMAS,
    Platform.SWITCH: SWITCH_SCHEMAS,
    Platform.TEXT: TEXT_SCHEMAS,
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
    new_entities = async_discover_child(entry, msg.node_id, child)

    node_children = entry.runtime_data.discovered_children[msg.node_id]
    if (discovered_child := node_children.get(child.id)) is None:
        return set()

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
    presentation = entry.runtime_data.gateway.const.Presentation
    if child.type not in presentation or child.type not in SUPPORTED_CHILD_TYPES:
        return []

    discovered_child = entry.runtime_data.discovered_children[node_id].setdefault(
        child.id, MySensorsDiscoveredChild()
    )
    if discovered_child.value_types == child.values.keys():
        # Only a new value type can give a new entity.
        return []

    new_entities = _find_new_entities(entry, node_id, child, discovered_child)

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
            [schema.entity_class(entry, node_id, child.id, entity_info)]
        )

    discovered_child.entities.extend(new_entities)
    discovered_child.value_types = set(child.values)
    return new_entities


@callback
def _find_new_entities(
    entry: MySensorsConfigEntry,
    node_id: int,
    child: ChildSensor,
    discovered_child: MySensorsDiscoveredChild,
) -> list[MySensorsEntityInfo]:
    """Match a child against the schemas and return the info of its new entities."""
    const = entry.runtime_data.gateway.const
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
            if missing_value_types := (
                schema.required_value_types - child.values.keys()
            ):
                _LOGGER.warning(
                    "Invalid %s on node %s, %s platform: %s requires value_type %s",
                    child,
                    node_id,
                    schema.platform,
                    const.Presentation(child.type).name,
                    ", ".join(
                        const.SetReq(missing_value_type).name
                        for missing_value_type in sorted(missing_value_types)
                    ),
                )
                continue
            new_entities.append(
                MySensorsEntityInfo(schema=schema, value_type=value_type)
            )
    return new_entities
