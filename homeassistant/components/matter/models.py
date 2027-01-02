"""Models used for the Matter integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from chip.clusters import Objects as clusters
from chip.clusters.Objects import Cluster, ClusterAttributeDescriptor
from matter_server.client.models.device_types import DeviceType
from matter_server.client.models.node import MatterEndpoint

from homeassistant.const import Platform

from .entity import MatterEntityDescription
from .semantic_tags import standard_tags

type SensorValueTypes = type[
    clusters.uint | int | clusters.Nullable | clusters.float32 | float
]


# A sentinel object to detect if a parameter is supplied or not.
class _UNSET_TYPE:
    pass


UNSET = _UNSET_TYPE()


class MatterDeviceInfo(TypedDict):
    """Dictionary with Matter Device info.

    Used to send to other Matter controllers,
    such as Google Home to prevent duplicated devices.

    Reference: https://developers.home.google.com/matter/device-deduplication
    """

    unique_id: str
    vendor_id: str  # vendorId hex string
    product_id: str  # productId hex string


@dataclass
class MatterEntityInfo:
    """Info discovered from (primary) Matter Attribute to create entity."""

    # MatterEndpoint to which the value(s) belongs
    endpoint: MatterEndpoint

    # the home assistant platform for which an entity should be created
    platform: Platform

    # All attributes that need to be watched by entity (incl. primary)
    attributes_to_watch: list[type[ClusterAttributeDescriptor]]

    # the entity description to use
    entity_description: MatterEntityDescription

    # entity class to use to instantiate the entity
    entity_class: type

    # the original discovery schema used to create this entity
    discovery_schema: MatterDiscoverySchema

    @property
    def primary_attribute(self) -> type[ClusterAttributeDescriptor]:
        """Return Primary Attribute belonging to the entity."""
        return self.attributes_to_watch[0]


@dataclass(frozen=True, kw_only=True)
class SemanticTag:
    """A semantic tag to look for in an endpoint's Descriptor TagList."""

    namespace_id: int
    tag: int
    # the tag's label, compared case-insensitively (None matches any label)
    label: str | None = None

    def on_endpoint(self, endpoint: MatterEndpoint) -> bool:
        """Return True if the endpoint's TagList contains this semantic tag."""
        return self.get_label(endpoint) is not None

    def get_label(self, endpoint: MatterEndpoint) -> str | None:
        """Return the label of this semantic tag in the endpoint's TagList.

        Returns an empty string for a matching tag without a label
        and None if the endpoint's TagList doesn't contain this tag.
        """
        for semantic_tag in standard_tags(endpoint):
            if (
                semantic_tag.namespaceID != self.namespace_id
                or semantic_tag.tag != self.tag
            ):
                continue
            label = semantic_tag.label if isinstance(semantic_tag.label, str) else ""
            if self.label is None or label.casefold() == self.label.casefold():
                return label
        return None


@dataclass
class MatterDiscoverySchema:
    """Matter discovery schema.

    The Matter endpoint and its (primary) Attribute
    for an entity must match these conditions.
    """

    # specify the hass platform for which this scheme applies (e.g. light, sensor)
    platform: Platform

    # platform-specific entity description
    entity_description: MatterEntityDescription

    # entity class to use to instantiate the entity
    entity_class: type

    # DISCOVERY OPTIONS

    # [required] attributes that ALL need to be present
    # on the node for this scheme to pass (minimal one == primary)
    required_attributes: tuple[type[ClusterAttributeDescriptor], ...]

    # [optional] the value's endpoint must contain this devicetype(s)
    device_type: tuple[type[DeviceType] | DeviceType, ...] | None = None

    # [optional] the value's endpoint must NOT contain this devicetype(s)
    not_device_type: tuple[type[DeviceType] | DeviceType, ...] | None = None

    # [optional] the endpoint's vendor_id must match ANY of these values
    vendor_id: tuple[int, ...] | None = None

    # [optional] the endpoint's product_id must match ANY of these values
    product_id: tuple[int, ...] | None = None

    # [optional] the endpoint's product_name must match ANY of these values
    product_name: tuple[str, ...] | None = None

    # [optional] the attribute's endpoint_id must match ANY of these values
    endpoint_id: tuple[int, ...] | None = None

    # [optional] attributes that MAY NOT be present
    # (on the same endpoint) for this scheme to pass
    absent_attributes: tuple[type[ClusterAttributeDescriptor], ...] | None = None

    # [optional] cluster(s) that MAY NOT be present
    # (on ANY endpoint) for this scheme to pass
    absent_clusters: tuple[type[Cluster], ...] | None = None

    # [optional] additional attributes that may be present (on the same endpoint)
    # these attributes are copied over to attributes_to_watch and
    # are not discovered by other entities
    optional_attributes: tuple[type[ClusterAttributeDescriptor], ...] | None = None

    # [optional] semantic tags that ALL need to be present
    # in the endpoint's Descriptor TagList for this scheme to pass
    semantic_tags: tuple[SemanticTag, ...] | None = None

    # [optional] semantic tags that MAY NOT be present
    # in the endpoint's Descriptor TagList for this scheme to pass
    absent_semantic_tags: tuple[SemanticTag, ...] | None = None

    # [optional] the primary attribute's cluster featuremap must contain this value
    # for example for the DoorSensor on a DoorLock Cluster.
    # Combine features with | to require all of them.
    featuremap_contains: int | None = None

    # [optional] the primary attribute's cluster ClusterRevision
    # must be at least this value (inclusive)
    cluster_revision_min: int | None = None

    # [optional] the primary attribute's cluster ClusterRevision
    # must be at most this value (inclusive)
    cluster_revision_max: int | None = None

    # [optional] the Matter server's schema version
    # must be at least this value (inclusive)
    server_schema_min: int | None = None

    # [optional] bool to specify if this primary value may be discovered
    # by multiple platforms
    allow_multi: bool = False

    # [optional] the primary attribute value may not be null/None
    allow_none_value: bool = False

    # [optional] only set up the entity if it already exists in the entity registry
    # and the user did not disable it
    deprecated: bool = False

    # [optional] the primary attribute value must contain this value
    # for example for the AcceptedCommandList
    # NOTE: only works for list values
    value_contains: Any = UNSET

    # [optional] the secondary (required) attribute value must contain this value
    # for example for the AcceptedCommandList
    # NOTE: only works for list values
    secondary_value_contains: Any = UNSET

    # [optional] the primary attribute value must NOT have this value
    # for example to filter out invalid values (such as empty string instead of null)
    # in case of a list value, the list may not contain this value
    value_is_not: Any = UNSET

    # [optional] the secondary (required) attribute value must NOT have this value
    # for example to filter out empty lists in list sensor values
    secondary_value_is_not: Any = UNSET

    # [optional] predicate that must return True for the endpoint to match
    endpoint_filter: Callable[[MatterEndpoint], bool] | None = None
