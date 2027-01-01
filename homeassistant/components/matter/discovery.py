"""Map Matter Nodes and Attributes to Home Assistant entities."""

from collections.abc import Generator

from chip.clusters.ClusterObjects import ClusterAttributeDescriptor, NullValue
from matter_server.client.models.node import MatterEndpoint

from homeassistant.const import Platform
from homeassistant.core import callback

from .binary_sensor import DISCOVERY_SCHEMAS as BINARY_SENSOR_SCHEMAS
from .button import DISCOVERY_SCHEMAS as BUTTON_SCHEMAS
from .camera import DISCOVERY_SCHEMAS as CAMERA_SCHEMAS
from .climate import DISCOVERY_SCHEMAS as CLIMATE_SENSOR_SCHEMAS
from .const import CLUSTER_REVISION_ATTRIBUTE_ID, FEATUREMAP_ATTRIBUTE_ID
from .cover import DISCOVERY_SCHEMAS as COVER_SCHEMAS
from .event import DISCOVERY_SCHEMAS as EVENT_SCHEMAS
from .fan import DISCOVERY_SCHEMAS as FAN_SCHEMAS
from .light import DISCOVERY_SCHEMAS as LIGHT_SCHEMAS
from .lock import DISCOVERY_SCHEMAS as LOCK_SCHEMAS
from .models import UNSET, MatterDiscoverySchema, MatterEntityInfo
from .notify import DISCOVERY_SCHEMAS as NOTIFY_SCHEMAS
from .number import DISCOVERY_SCHEMAS as NUMBER_SCHEMAS
from .select import DISCOVERY_SCHEMAS as SELECT_SCHEMAS
from .sensor import DISCOVERY_SCHEMAS as SENSOR_SCHEMAS
from .siren import DISCOVERY_SCHEMAS as SIREN_SCHEMAS
from .switch import DISCOVERY_SCHEMAS as SWITCH_SCHEMAS
from .update import DISCOVERY_SCHEMAS as UPDATE_SCHEMAS
from .vacuum import DISCOVERY_SCHEMAS as VACUUM_SCHEMAS
from .valve import DISCOVERY_SCHEMAS as VALVE_SCHEMAS
from .water_heater import DISCOVERY_SCHEMAS as WATER_HEATER_SCHEMAS

DISCOVERY_SCHEMAS: dict[Platform, list[MatterDiscoverySchema]] = {
    Platform.BINARY_SENSOR: BINARY_SENSOR_SCHEMAS,
    Platform.BUTTON: BUTTON_SCHEMAS,
    Platform.CAMERA: CAMERA_SCHEMAS,
    Platform.CLIMATE: CLIMATE_SENSOR_SCHEMAS,
    Platform.COVER: COVER_SCHEMAS,
    Platform.EVENT: EVENT_SCHEMAS,
    Platform.FAN: FAN_SCHEMAS,
    Platform.LIGHT: LIGHT_SCHEMAS,
    Platform.LOCK: LOCK_SCHEMAS,
    Platform.NOTIFY: NOTIFY_SCHEMAS,
    Platform.NUMBER: NUMBER_SCHEMAS,
    Platform.SELECT: SELECT_SCHEMAS,
    Platform.SENSOR: SENSOR_SCHEMAS,
    Platform.SIREN: SIREN_SCHEMAS,
    Platform.SWITCH: SWITCH_SCHEMAS,
    Platform.UPDATE: UPDATE_SCHEMAS,
    Platform.VACUUM: VACUUM_SCHEMAS,
    Platform.VALVE: VALVE_SCHEMAS,
    Platform.WATER_HEATER: WATER_HEATER_SCHEMAS,
}
SUPPORTED_PLATFORMS = tuple(DISCOVERY_SCHEMAS)


@callback
def iter_schemas() -> Generator[MatterDiscoverySchema]:
    """Iterate over all available discovery schemas."""
    for platform_schemas in DISCOVERY_SCHEMAS.values():
        yield from platform_schemas


def _matches_cluster_revision(
    endpoint: MatterEndpoint,
    primary_attribute: type[ClusterAttributeDescriptor],
    schema: MatterDiscoverySchema,
) -> bool:
    """Return whether the endpoint's ClusterRevision matches the schema."""
    if schema.cluster_revision_min is None and schema.cluster_revision_max is None:
        return True
    raw_cluster_revision = endpoint.get_attribute_value(
        primary_attribute.cluster_id, CLUSTER_REVISION_ATTRIBUTE_ID
    )
    if raw_cluster_revision in (None, NullValue, 0):
        # ClusterRevision starts at 1 (Matter spec 7.13.1); 0 means the
        # attribute could not be read, so do not filter out the schema
        return True
    cluster_revision_value = int(raw_cluster_revision)
    if (
        schema.cluster_revision_min is not None
        and cluster_revision_value < schema.cluster_revision_min
    ) or (
        schema.cluster_revision_max is not None
        and cluster_revision_value > schema.cluster_revision_max
    ):
        return False
    return True


@callback
def async_discover_entities(  # noqa: C901
    endpoint: MatterEndpoint, server_schema: int
) -> Generator[MatterEntityInfo]:
    """Run discovery on MatterEndpoint and return matching MatterEntityInfo(s)."""
    discovered_attributes: set[type[ClusterAttributeDescriptor]] = set()
    device_info = endpoint.device_info
    for schema in iter_schemas():
        # abort if attribute(s) already discovered
        if any(x in schema.required_attributes for x in discovered_attributes):
            continue

        # check minimum server schema version
        if (
            schema.server_schema_min is not None
            and server_schema < schema.server_schema_min
        ):
            continue

        primary_attribute = schema.required_attributes[0]

        # check vendor_id
        if schema.vendor_id is not None and (
            device_info is None or device_info.vendorID not in schema.vendor_id
        ):
            continue

        # check product_id
        if schema.product_id is not None and (
            device_info is None or device_info.productID not in schema.product_id
        ):
            continue

        # check product_name
        if schema.product_name is not None and (
            device_info is None or device_info.productName not in schema.product_name
        ):
            continue

        # check required device_type
        if schema.device_type is not None and not any(
            x in schema.device_type for x in endpoint.device_types
        ):
            continue

        # check absent device_type
        if schema.not_device_type is not None and any(
            x in schema.not_device_type for x in endpoint.device_types
        ):
            continue

        # check endpoint_id
        if (
            schema.endpoint_id is not None
            and endpoint.endpoint_id not in schema.endpoint_id
        ):
            continue

        # check required attributes
        if schema.required_attributes is not None and not all(
            endpoint.has_attribute(None, val_schema)
            for val_schema in schema.required_attributes
        ):
            continue

        # check for endpoint-attributes that may not be present
        if schema.absent_attributes is not None and any(
            endpoint.has_attribute(None, val_schema)
            for val_schema in schema.absent_attributes
        ):
            continue

        # check for clusters that may not be present
        if schema.absent_clusters is not None and any(
            endpoint.node.has_cluster(val_schema)
            for val_schema in schema.absent_clusters
        ):
            continue

        # check for semantic tags that need to be present on the endpoint
        if schema.semantic_tags is not None and not all(
            semantic_tag.on_endpoint(endpoint) for semantic_tag in schema.semantic_tags
        ):
            continue

        # check for semantic tags that may not be present on the endpoint
        if schema.absent_semantic_tags is not None and any(
            semantic_tag.on_endpoint(endpoint)
            for semantic_tag in schema.absent_semantic_tags
        ):
            continue

        # check for required features in cluster featuremap (all must be set)
        if (
            schema.featuremap_contains is not None
            and (
                int(
                    endpoint.get_attribute_value(
                        primary_attribute.cluster_id, FEATUREMAP_ATTRIBUTE_ID
                    )
                )
                & schema.featuremap_contains
            )
            != schema.featuremap_contains
        ):
            continue

        # check for required cluster revision range
        if not _matches_cluster_revision(endpoint, primary_attribute, schema):
            continue

        # BEGIN checks on actual attribute values
        # these are the least likely to be used and least
        # efficient, so they are checked last

        # check if PRIMARY value exists but is none/null
        if not schema.allow_none_value and any(
            endpoint.get_attribute_value(None, val_schema) in (None, NullValue)
            for val_schema in schema.required_attributes
        ):
            continue

        # check for required value in PRIMARY attribute
        primary_value = endpoint.get_attribute_value(None, primary_attribute)
        if schema.value_contains is not UNSET and (
            isinstance(primary_value, list)
            and schema.value_contains not in primary_value
        ):
            continue

        # check for value that may not be present in PRIMARY attribute
        if schema.value_is_not is not UNSET and (
            schema.value_is_not == primary_value
            or (
                isinstance(primary_value, list) and schema.value_is_not in primary_value
            )
        ):
            continue

        # check for value that may not be present in SECONDARY attribute
        secondary_attribute = (
            schema.required_attributes[1]
            if len(schema.required_attributes) > 1
            else None
        )
        secondary_value = (
            endpoint.get_attribute_value(None, secondary_attribute)
            if secondary_attribute
            else None
        )
        if schema.secondary_value_is_not is not UNSET and (
            (schema.secondary_value_is_not == secondary_value)
            or (
                isinstance(secondary_value, list)
                and schema.secondary_value_is_not in secondary_value
            )
        ):
            continue

        # check for required value in SECONDARY attribute
        if schema.secondary_value_contains is not UNSET and (
            isinstance(secondary_value, list)
            and schema.secondary_value_contains not in secondary_value
        ):
            continue

        if schema.endpoint_filter is not None and not schema.endpoint_filter(endpoint):
            continue

        # FINISH all validation checks
        # all checks passed, this value belongs to an entity

        attributes_to_watch = list(schema.required_attributes)
        if schema.optional_attributes:
            # check optional attributes
            for optional_attribute in schema.optional_attributes:
                if (
                    optional_attribute not in attributes_to_watch
                    and endpoint.has_attribute(None, optional_attribute)
                ):
                    attributes_to_watch.append(optional_attribute)

        yield MatterEntityInfo(
            endpoint=endpoint,
            platform=schema.platform,
            attributes_to_watch=attributes_to_watch,
            entity_description=schema.entity_description,
            entity_class=schema.entity_class,
            discovery_schema=schema,
        )

        # prevent re-discovery of the primary attribute if not allowed
        if not schema.allow_multi:
            discovered_attributes.update(schema.required_attributes)
