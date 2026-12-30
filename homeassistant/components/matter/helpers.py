"""Provide integration helpers that are aware of the matter integration."""

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from chip.clusters import Objects as clusters
from matter_server.client.models.device_types import GenericSwitch, OnOffPlugInUnit
from matter_server.common.custom_clusters import EveCluster

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, ID_TYPE_DEVICE_ID
from .semantic_tags import (
    ChildDeviceName,
    resolve_extended_group_names,
    resolve_group_names,
)

if TYPE_CHECKING:
    from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
    from matter_ble_proxy import MatterBleProxy
    from matter_server.client.models.device_types import DeviceType
    from matter_server.client.models.node import MatterEndpoint, MatterNode
    from matter_server.common.models import ServerInfoMessage

    from .adapter import MatterAdapter
    from .models import MatterEntityInfo


# Output device types whose named sibling endpoints split into child devices.
# Limited to the types we have multi-endpoint fixtures for.
CHILD_DEVICE_TYPES: set[type[DeviceType]] = {
    OnOffPlugInUnit,
}

# Button device types whose endpoints split into child devices next to the node's
# outputs, when those split and the outputs' name source names the buttons too,
# e.g. the extra buttons of a wall switch named by position. See
# `_button_child_device_names`.
BUTTON_CHILD_DEVICE_TYPES: set[type[DeviceType]] = {
    GenericSwitch,
}

# Device types whose endpoints can split into child devices
_SPLITTABLE_DEVICE_TYPES = CHILD_DEVICE_TYPES | BUTTON_CHILD_DEVICE_TYPES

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

    Only meaningful for endpoints that map to the node device, see
    `endpoint_requires_child_device`.
    """
    return f"{get_device_id(server_info, endpoint)}-{endpoint.endpoint_id}"


def get_child_device_identifier(
    server_info: ServerInfoMessage,
    endpoint: MatterEndpoint,
) -> tuple[str, str]:
    """Return the device registry identifier of the endpoint's child device."""
    return (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{get_child_device_id(server_info, endpoint)}")


def _endpoint_maps_to_node_device(endpoint: MatterEndpoint) -> bool:
    """Return if the endpoint's entities collapse onto the node (parent) device.

    False for the root endpoint, bridged endpoints (already separate HA devices)
    and composed-part endpoints (collapsed onto their compose parent device). Only
    these node-device endpoints can collide with, or be split off from, each other.
    """
    node = endpoint.node
    return not (
        node.is_bridge_device
        or endpoint.endpoint_id == 0
        or endpoint.is_bridged_device
        or node.get_compose_parent(endpoint.endpoint_id) is not None
    )


def get_child_device_names(node: MatterNode) -> dict[int, ChildDeviceName]:
    """Return the child device name of every endpoint of the node that splits.

    Endpoints that map to the node device and are linked by sharing a device type
    of CHILD_DEVICE_TYPES form a sibling group, e.g. the sockets of a multi-socket
    plug. A group splits into child devices only when one name source (semantic
    tags or vendor labels) names every endpoint of the group with distinct names,
    and those names don't collide with the names of another group of the node.
    Next to outputs that split, the node's buttons may split too, see
    `_button_child_device_names`. An endpoint that isn't in the result doesn't
    split.
    """
    groups: list[list[MatterEndpoint]] = []
    for endpoint in node.endpoints.values():
        if not _endpoint_maps_to_node_device(endpoint):
            continue
        if not (splittable_types := CHILD_DEVICE_TYPES & endpoint.device_types):
            continue
        linked = [
            group
            for group in groups
            if any(splittable_types & other.device_types for other in group)
        ]
        groups = [group for group in groups if group not in linked]
        groups.append([endpoint, *(other for group in linked for other in group)])

    group_names = [
        names
        for group in groups
        if len(group) > 1 and (names := resolve_group_names(group)) is not None
    ]
    child_device_names: dict[int, ChildDeviceName] = {}
    for names in group_names:
        keys = {name.comparison_key for name in names.values()}
        if any(
            other is not names
            and keys & {name.comparison_key for name in other.values()}
            for other in group_names
        ):
            continue
        child_device_names.update(names)
    if child_device_names:
        child_device_names.update(_button_child_device_names(node, child_device_names))
    return child_device_names


def _button_child_device_names(
    node: MatterNode, output_names: dict[int, ChildDeviceName]
) -> dict[int, ChildDeviceName]:
    """Return the child device names of the buttons of a node whose outputs split.

    The button endpoints split when the name source that names the outputs also
    names the buttons, all with distinct names. Otherwise they stay on the node
    device; they never stop the outputs from splitting.
    """
    buttons = [
        endpoint
        for endpoint in node.endpoints.values()
        if endpoint.endpoint_id not in output_names
        and _endpoint_maps_to_node_device(endpoint)
        and BUTTON_CHILD_DEVICE_TYPES & endpoint.device_types
        and not CHILD_DEVICE_TYPES & endpoint.device_types
    ]
    if not buttons:
        return {}
    outputs = [node.endpoints[endpoint_id] for endpoint_id in output_names]
    names = resolve_extended_group_names(outputs, buttons)
    if names is None or any(
        names[endpoint_id] != name for endpoint_id, name in output_names.items()
    ):
        return {}
    return {endpoint.endpoint_id: names[endpoint.endpoint_id] for endpoint in buttons}


def endpoint_requires_child_device(endpoint: MatterEndpoint) -> bool:
    """Return if the endpoint should be represented as its own child device.

    True for an endpoint of a sibling group that splits into named child devices,
    or a button next to them, see `get_child_device_names`. Its entities are then
    placed on its own child device, apart from those of a vendor cluster or a Node
    Topology electrical measurement covering the node, see
    `get_entity_child_device_owner`.
    """
    # Skip naming the whole node for endpoints that can never split.
    if not _endpoint_maps_to_node_device(endpoint) or not (
        _SPLITTABLE_DEVICE_TYPES & endpoint.device_types
    ):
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


def get_child_device_owner(endpoint: MatterEndpoint) -> MatterEndpoint | None:
    """Return the endpoint whose child device holds the endpoint's entities.

    An endpoint split into its own child device owns it, and the parts of a
    composed device go with their compose parent. A measurement endpoint whose
    Power Topology covers exactly one split endpoint (e.g. the power sensor of
    one socket of a power strip) goes to that endpoint's child device.
    Returns None when the entities stay on the node (or bridged) device.
    """
    device_endpoint = get_device_endpoint(endpoint)
    if endpoint_requires_child_device(device_endpoint):
        return device_endpoint
    if device_endpoint is not endpoint or not _endpoint_maps_to_node_device(endpoint):
        return None
    if (
        (measured_id := get_power_topology_endpoint_id(endpoint)) is not None
        and measured_id != endpoint.endpoint_id
        and (measured := endpoint.node.endpoints.get(measured_id)) is not None
        and endpoint_requires_child_device(measured)
    ):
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
