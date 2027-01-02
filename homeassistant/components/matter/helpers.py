"""Provide integration helpers that are aware of the matter integration."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from weakref import WeakKeyDictionary

from chip.clusters import Objects as clusters
from matter_server.client.models.device_types import ElectricalSensor, OnOffPlugInUnit
from matter_server.common.custom_clusters import EveCluster

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, ID_TYPE_DEVICE_ID
from .semantic_tags import ChildDeviceName, resolve_group_names

if TYPE_CHECKING:
    from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
    from matter_ble_proxy import MatterBleProxy
    from matter_server.client.models.device_types import DeviceType
    from matter_server.client.models.node import MatterEndpoint, MatterNode
    from matter_server.common.models import ServerInfoMessage

    from .adapter import MatterAdapter
    from .models import MatterEntityInfo
    from .thread_border_router import ThreadDatasetImporter


# Output device types whose named sibling endpoints split into child devices.
# Siblings are either direct endpoints of the node device (e.g. the sockets of
# a multi-socket plug) or composed parts sharing the same compose parent (e.g.
# the phase sensors of a multi-phase electrical meter behind a Matter bridge).
# Limited to the types we have multi-endpoint fixtures for.
CHILD_DEVICE_TYPES: set[type[DeviceType]] = {
    ElectricalSensor,
    OnOffPlugInUnit,
}

# Types of CHILD_DEVICE_TYPES limited to composed-part sibling groups. An
# Electrical Sensor used as an ordinary node-device sibling instead gets its
# child device through Power Topology (see `get_child_device_owner`), so
# grouping it there too would compete with that, e.g. the sockets and their own
# measurement endpoints of a multi-socket power strip tagged with the same
# numbers.
COMPOSED_ONLY_CHILD_DEVICE_TYPES: set[type[DeviceType]] = {ElectricalSensor}

# Vendor clusters whose entities stay on the node device, also on an endpoint that
# splits into a child device. The Eve Energy dual outlet carries the Eve cluster
# only on its first outlet's endpoint, while its readings appear to cover the
# whole device. They keep that outlet's name suffix, so their entity IDs don't
# change.
NODE_DEVICE_CLUSTER_IDS: set[int] = {EveCluster.id}

# Electrical measurement clusters whose entities stay on the node device when
# the endpoint's Power Topology reports Node Topology, see `_has_node_topology`.
ELECTRICAL_MEASUREMENT_CLUSTER_IDS: set[int] = {
    clusters.ElectricalPowerMeasurement.id,
    clusters.ElectricalEnergyMeasurement.id,
}


# The result of `get_child_device_names` per node, until the adapter
# invalidates it when the node changes, see `invalidate_child_device_names`.
_CHILD_DEVICE_NAMES: WeakKeyDictionary[MatterNode, Mapping[int, ChildDeviceName]] = (
    WeakKeyDictionary()
)


class MissingNode(HomeAssistantError):
    """Exception raised when we can't find a node."""


def write_error_status(result: Any) -> int | None:
    """Return the first unsuccessful Matter status of a write response, if any.

    A write is answered with a list of per-path results rather than an error, so
    a device rejecting the write otherwise looks like a successful service call.
    """
    if not isinstance(result, list):
        return None
    for item in result:
        status: int | None = item.get("Status") if isinstance(item, dict) else None
        if status:
            return status
    return None


@dataclass
class MatterEntryData:
    """Hold Matter data for the config entry."""

    adapter: MatterAdapter
    listen_task: asyncio.Task
    thread_datasets: ThreadDatasetImporter
    ble_proxy: MatterBleProxy | None = None


type MatterConfigEntry = ConfigEntry[MatterEntryData]


@callback
def get_matter(hass: HomeAssistant) -> MatterAdapter:
    """Return MatterAdapter instance."""
    # NOTE: This assumes only one Matter connection/fabric can exist.
    # Shall we support connecting to multiple servers in the client or by
    # config entries? In case of the config entry we need to fix this.
    entries: list[MatterConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data.adapter


def get_discovery_key(endpoint: MatterEndpoint, entity_info: MatterEntityInfo) -> str:
    """Return the key under which the adapter tracks a discovered entity."""
    return (
        f"{entity_info.platform}_{endpoint.node.node_id}_{endpoint.endpoint_id}_"
        f"{entity_info.primary_attribute.cluster_id}_"
        f"{entity_info.primary_attribute.attribute_id}_"
        f"{entity_info.entity_description.key}"
    )


def get_operational_instance_id(
    server_info: ServerInfoMessage,
    node: MatterNode,
) -> str:
    """Return `Operational Instance Name` for given MatterNode."""
    fabric_id_hex = f"{server_info.compressed_fabric_id:016X}"
    node_id_hex = f"{node.node_id:016X}"
    # Operational instance id matches the mDNS advertisement for the node
    # this is the recommended ID to recognize a unique matter node (within a fabric).
    return f"{fabric_id_hex}-{node_id_hex}"


def get_device_endpoint(endpoint: MatterEndpoint) -> MatterEndpoint:
    """Return the endpoint the HA device for the given MatterEndpoint is derived from.

    All endpoints of a composed device are represented by a single HA device, derived
    from the compose parent.
    Example: Philips Hue motion sensor on Hue Hub (bridged to Matter).
    """
    return endpoint.node.get_compose_parent(endpoint.endpoint_id) or endpoint


def _get_device_id_for_device_endpoint(
    server_info: ServerInfoMessage, device_endpoint: MatterEndpoint
) -> str:
    """Return HA device_id for the endpoint a device is derived from."""
    operational_instance_id = get_operational_instance_id(
        server_info, device_endpoint.node
    )
    if device_endpoint.is_bridged_device:
        # Append endpoint ID if this endpoint is a bridged device
        postfix = str(device_endpoint.endpoint_id)
    else:
        # this should be compatible with previous versions
        postfix = "MatterNodeDevice"
    return f"{operational_instance_id}-{postfix}"


def get_device_id(
    server_info: ServerInfoMessage,
    endpoint: MatterEndpoint,
) -> str:
    """Return HA device_id for the given MatterEndpoint."""
    return _get_device_id_for_device_endpoint(
        server_info, get_device_endpoint(endpoint)
    )


def get_legacy_device_id(
    server_info: ServerInfoMessage,
    endpoint: MatterEndpoint,
) -> str:
    """Return the device_id matter-python-client <1.5.0 would have generated.

    matter-python-client 1.5.0 changed `get_compose_parent()` to resolve to the top
    of a composition instead of the closest parent, which can change the device_id
    (and therefore entity unique_id) of a part nested below another part. Only used
    to find entity registry entries that still use the pre-1.5.0 unique_id so they
    can be migrated.
    """
    closest_parent = endpoint.node.get_closest_compose_parent(endpoint.endpoint_id)
    return _get_device_id_for_device_endpoint(server_info, closest_parent or endpoint)


def get_entity_unique_id(
    device_id: str, endpoint: MatterEndpoint, entity_info: MatterEntityInfo
) -> str:
    """Return the unique_id for an entity discovered on a MatterEndpoint."""
    primary_attribute = entity_info.primary_attribute
    return (
        f"{device_id}-"
        f"{endpoint.endpoint_id}-"
        f"{entity_info.entity_description.key}-"
        f"{primary_attribute.cluster_id}-"
        f"{primary_attribute.attribute_id}"
    )


def get_child_device_id(
    server_info: ServerInfoMessage,
    endpoint: MatterEndpoint,
) -> str:
    """Return HA device_id for the child device of the given MatterEndpoint.

    Only meaningful for an endpoint that splits into its own child device, see
    `endpoint_requires_child_device`.
    """
    return f"{get_device_id(server_info, endpoint)}-{endpoint.endpoint_id}"


def get_child_device_identifier(
    server_info: ServerInfoMessage,
    endpoint: MatterEndpoint,
) -> tuple[str, str]:
    """Return the device registry identifier of the endpoint's child device."""
    return (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{get_child_device_id(server_info, endpoint)}")


def _parent_device_endpoint(endpoint: MatterEndpoint) -> MatterEndpoint:
    """Return the endpoint of the HA device a child device of the endpoint hangs off.

    The bridged device of the endpoint's composition behind a bridge, otherwise
    the node's root endpoint, as all other endpoints share the node device.
    """
    device_endpoint = get_device_endpoint(endpoint)
    if device_endpoint.is_bridged_device:
        return device_endpoint
    return endpoint.node.endpoints[0]


def _sibling_scope(endpoint: MatterEndpoint) -> MatterEndpoint | None:
    """Return the endpoint whose HA device the endpoint's siblings must share.

    The endpoint's compose parent, since the siblings of a composed part are
    its parent's other composed parts (e.g. the phase sensors of a multi-phase
    electrical meter), checked first since a composed part splits off even
    when its node is a bridge. Otherwise None for an endpoint that can't be
    part of a splittable sibling group: the root endpoint, and a bridged
    endpoint, since it already has its own HA device. Otherwise the node's
    root endpoint, since the siblings of an ordinary endpoint are the node's
    other ordinary endpoints (e.g. the sockets of a multi-socket plug).
    """
    node = endpoint.node
    if (parent := node.get_compose_parent(endpoint.endpoint_id)) is not None:
        return parent
    if endpoint.endpoint_id == 0 or node.is_bridge_device or endpoint.is_bridged_device:
        return None
    return node.endpoints[0]


def _splittable_types(endpoint: MatterEndpoint) -> set[type[DeviceType]]:
    """Return the types of CHILD_DEVICE_TYPES the endpoint could split by.

    Excludes COMPOSED_ONLY_CHILD_DEVICE_TYPES for an endpoint that isn't a
    composed part of another endpoint, or whose Power Topology names another
    endpoint, since it then goes with that endpoint's child device instead, see
    `get_child_device_owner`.
    """
    types = CHILD_DEVICE_TYPES & endpoint.device_types
    if endpoint.node.get_compose_parent(endpoint.endpoint_id) is None or (
        _get_measured_endpoint(endpoint) is not None
    ):
        types -= COMPOSED_ONLY_CHILD_DEVICE_TYPES
    return types


def invalidate_child_device_names(node: MatterNode) -> None:
    """Drop the cached child device names of the node, after it changed."""
    _CHILD_DEVICE_NAMES.pop(node, None)


def get_child_device_names(node: MatterNode) -> Mapping[int, ChildDeviceName]:
    """Return the child device name of every endpoint of the node that splits.

    Cached per node, as it is looked up for every endpoint and entity of the
    node, until `invalidate_child_device_names` is called.
    """
    if (names := _CHILD_DEVICE_NAMES.get(node)) is None:
        names = _CHILD_DEVICE_NAMES[node] = _resolve_child_device_names(node)
    return names


def _resolve_child_device_names(node: MatterNode) -> dict[int, ChildDeviceName]:
    """Resolve the child device name of every endpoint of the node that splits.

    Endpoints that share a sibling scope (see `_sibling_scope`) and are linked by
    sharing a device type of `_splittable_types` form a sibling group, e.g. the
    sockets of a multi-socket plug, or the phase sensors of a multi-phase
    electrical meter. A group splits into child devices only when one name
    source (semantic tags or vendor labels) names every endpoint of the group
    with distinct names, and those names don't collide with the names of
    another group whose child devices hang off the same HA device (see
    `_parent_device_endpoint`). On a collision, a group of the device's own
    endpoints (e.g. the sockets of a multi-socket plug) wins over a group of
    composed parts below one of them; otherwise neither group splits. An
    endpoint that isn't in the result doesn't split.
    """
    groups: list[tuple[MatterEndpoint, list[MatterEndpoint]]] = []
    for endpoint in node.endpoints.values():
        if (scope := _sibling_scope(endpoint)) is None:
            continue
        if not (splittable_types := _splittable_types(endpoint)):
            continue
        linked = [
            group
            for group_scope, group in groups
            if group_scope == scope
            and any(splittable_types & _splittable_types(other) for other in group)
        ]
        groups = [
            (group_scope, group) for group_scope, group in groups if group not in linked
        ]
        groups.append(
            (scope, [endpoint, *(other for group in linked for other in group)])
        )

    group_names = [
        (scope, names)
        for scope, group in groups
        if len(group) > 1 and (names := resolve_group_names(group)) is not None
    ]
    child_device_names: dict[int, ChildDeviceName] = {}
    for scope, names in group_names:
        parent = _parent_device_endpoint(scope)
        keys = {name.comparison_key for name in names.values()}
        if any(
            other_names is not names
            and _parent_device_endpoint(other_scope) == parent
            and (other_scope == parent or scope != parent)
            and keys & {name.comparison_key for name in other_names.values()}
            for other_scope, other_names in group_names
        ):
            continue
        child_device_names.update(names)
    return child_device_names


def endpoint_requires_child_device(endpoint: MatterEndpoint) -> bool:
    """Return if the endpoint should be represented as its own child device.

    True for an endpoint of a sibling group that splits into named child devices,
    see `get_child_device_names`. Its entities are then placed on its own child
    device, apart from those of a vendor cluster or a Node Topology electrical
    measurement covering the node, see `get_entity_child_device_owner`.
    """
    # Skip resolving the whole group for endpoints that can never split.
    if _sibling_scope(endpoint) is None or not _splittable_types(endpoint):
        return False
    return endpoint.endpoint_id in get_child_device_names(endpoint.node)


def _has_node_topology(endpoint: MatterEndpoint) -> bool:
    """Return if the endpoint's Power Topology cluster covers the whole node.

    The Node Topology feature means the endpoint's electrical measurements are
    for the whole node, not just itself, e.g. a multi-relay module whose only
    Electrical Sensor endpoint, measuring the whole module, also hosts one of
    its relays.
    """
    feature_map = endpoint.get_attribute_value(
        None, clusters.PowerTopology.Attributes.FeatureMap
    )
    return bool(
        feature_map
        and feature_map & clusters.PowerTopology.Bitmaps.Feature.kNodeTopology
    )


def get_power_topology_endpoint_id(endpoint: MatterEndpoint) -> int | None:
    """Return the single endpoint the endpoint's Power Topology SET lists, if any."""
    feature_map = endpoint.get_attribute_value(
        None, clusters.PowerTopology.Attributes.FeatureMap
    )
    if not (
        feature_map
        and feature_map & clusters.PowerTopology.Bitmaps.Feature.kSetTopology
    ):
        return None
    # AvailableEndpoints is fixed, unlike ActiveEndpoints.
    available_endpoints: list[int] | None = endpoint.get_attribute_value(
        None, clusters.PowerTopology.Attributes.AvailableEndpoints
    )
    if not available_endpoints or len(available_endpoints) != 1:
        return None
    return available_endpoints[0]


def _get_measured_endpoint(endpoint: MatterEndpoint) -> MatterEndpoint | None:
    """Return the other endpoint of the same HA device the endpoint's Power Topology names."""
    if (
        measured_id := get_power_topology_endpoint_id(endpoint)
    ) is None or measured_id == endpoint.endpoint_id:
        return None
    if (measured := endpoint.node.endpoints.get(measured_id)) is None or (
        _parent_device_endpoint(measured) != _parent_device_endpoint(endpoint)
    ):
        return None
    return measured


def get_child_device_owner(endpoint: MatterEndpoint) -> MatterEndpoint | None:
    """Return the endpoint whose child device holds the endpoint's entities.

    An endpoint split into its own child device owns it; this covers both an
    ordinary node-device sibling (e.g. one socket of a multi-socket plug) and a
    composed part splitting off from its compose parent's other composed parts
    (e.g. one phase sensor of a multi-phase electrical meter). A composed part
    that doesn't split itself instead goes with the child device of the closest
    part it is nested below that splits (e.g. a temperature sensor composed
    under one socket of a multi-socket plug). A measurement endpoint whose
    Power Topology covers exactly one split endpoint of the same HA device
    (e.g. the power sensor of one socket of a power strip) goes to that
    endpoint's child device. Returns None when the entities stay on the node
    (bridged, or composed-parent) device.
    """
    if endpoint_requires_child_device(endpoint):
        return endpoint
    node = endpoint.node
    seen = {endpoint.endpoint_id}
    parent = node.get_closest_compose_parent(endpoint.endpoint_id)
    while parent is not None and parent.endpoint_id not in seen:
        if endpoint_requires_child_device(parent):
            return parent
        seen.add(parent.endpoint_id)
        parent = node.get_closest_compose_parent(parent.endpoint_id)
    if _sibling_scope(endpoint) is None:
        return None
    if (
        measured := _get_measured_endpoint(endpoint)
    ) is not None and endpoint_requires_child_device(measured):
        return measured
    return None


def get_entity_child_device_owner(
    endpoint: MatterEndpoint, primary_attribute: type[ClusterAttributeDescriptor]
) -> MatterEndpoint | None:
    """Return the endpoint whose child device holds an entity of the endpoint.

    Like `get_child_device_owner`, except that the entities of a vendor cluster
    covering the whole node, or of an electrical measurement cluster the
    endpoint's Power Topology reports as covering the whole node (see
    `_has_node_topology`), stay on the node device.
    """
    if primary_attribute.cluster_id in NODE_DEVICE_CLUSTER_IDS:
        return None
    if primary_attribute.cluster_id in ELECTRICAL_MEASUREMENT_CLUSTER_IDS and (
        _has_node_topology(endpoint)
    ):
        return None
    return get_child_device_owner(endpoint)


def get_node_device_identifier(
    server_info: ServerInfoMessage, node_id: int
) -> tuple[str, str]:
    """Return the device registry identifier for the node-level device of a node."""
    fabric_id_hex = f"{server_info.compressed_fabric_id:016X}"
    node_id_hex = f"{node_id:016X}"
    return (
        DOMAIN,
        f"{ID_TYPE_DEVICE_ID}_{fabric_id_hex}-{node_id_hex}-MatterNodeDevice",
    )


@callback
def node_from_ha_device_id(hass: HomeAssistant, ha_device_id: str) -> MatterNode | None:
    """Get node id from ha device id."""
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get(ha_device_id)
    if device is None:
        raise MissingNode(f"Invalid device ID: {ha_device_id}")
    return get_node_from_device_entry(hass, device)


@callback
def get_device_endpoints(
    hass: HomeAssistant, ha_device_id: str
) -> tuple[MatterNode, list[MatterEndpoint]]:
    """Return the node of a device and the endpoints the device stands for.

    Not those of bridged devices and child devices on the same node. Raise
    MissingNode for a device of no Matter node.
    """
    if (node := node_from_ha_device_id(hass, ha_device_id)) is None:
        raise MissingNode(
            f"Could not resolve Matter node from device id {ha_device_id}"
        )
    # Found by the node lookup above, a child device included.
    device = cast("dr.DeviceEntry", dr.async_get(hass).async_get(ha_device_id))
    server_info = cast("ServerInfoMessage", get_matter(hass).matter_client.server_info)

    def is_own(endpoint: MatterEndpoint) -> bool:
        # An endpoint split into a child device stands for that one.
        if (owner := get_child_device_owner(endpoint)) is not None:
            return get_child_device_identifier(server_info, owner) in device.identifiers
        device_id = get_device_id(server_info, endpoint)
        return (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{device_id}") in device.identifiers

    return node, [endpoint for endpoint in node.endpoints.values() if is_own(endpoint)]


def get_device_id_from_identifiers(device: dr.AnyDeviceEntry) -> str | None:
    """Return the Matter device id in the identifiers of a device entry."""
    prefix = f"{ID_TYPE_DEVICE_ID}_"
    for domain, value in device.identifiers:
        if domain == DOMAIN and value.startswith(prefix):
            return value.removeprefix(prefix)
    return None


@callback
def get_node_from_device_entry(
    hass: HomeAssistant, device: dr.AnyDeviceEntry
) -> MatterNode | None:
    """Return MatterNode from device entry."""
    matter = get_matter(hass)
    if (device_id := get_device_id_from_identifiers(device)) is None:
        return None

    matter_client = matter.matter_client
    server_info = matter_client.server_info

    if server_info is None:
        raise RuntimeError("Matter server information is not available")

    return next(
        (
            node
            for node in matter_client.get_nodes()
            for endpoint in node.endpoints.values()
            if device_id
            in (
                get_device_id(server_info, endpoint),
                get_child_device_id(server_info, endpoint),
            )
        ),
        None,
    )
