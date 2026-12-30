"""Provide models for the Z-Wave integration."""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

from awesomeversion import AwesomeVersion
from zwave_js_server.const import CommandClass, LogLevel
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.endpoint import Endpoint
from zwave_js_server.model.node import EndpointGroup, Node as ZwaveNode
from zwave_js_server.model.value import (
    ConfigurationValue as ZwaveConfigurationValue,
    Value as ZwaveValue,
    get_value_id_str,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.helpers.entity import EntityDescription

if TYPE_CHECKING:
    from _typeshed import DataclassInstance
    from zwave_js_server.client import Client as ZwaveClient

    from . import DriverEvents


@dataclass
class ZwaveJSData:
    """Data for zwave_js runtime data."""

    client: ZwaveClient
    driver_events: DriverEvents
    old_server_log_level: LogLevel | None = None
    # Serializes routing table reads, which require the radio to be off
    network_neighbors_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # IDs of the nodes whose update entity also offers beta firmware
    beta_firmware_node_ids: set[int] = field(default_factory=set)


type ZwaveJSConfigEntry = ConfigEntry[ZwaveJSData]


@dataclass
class ZwaveValueID:
    """Class to represent a value ID."""

    property_: str | int
    command_class: int
    endpoint: int | None = None
    property_key: str | int | None = None


class ValueType(StrEnum):
    """Enum with all value types."""

    ANY = "any"
    BOOLEAN = "boolean"
    NUMBER = "number"
    STRING = "string"


class DataclassMustHaveAtLeastOne:
    """A dataclass that must have at least one input parameter that is not None."""

    def __post_init__(self: DataclassInstance) -> None:
        """Post dataclass initialization."""
        if all(val is None for val in asdict(self).values()):
            raise ValueError("At least one input parameter must not be None")


@dataclass
class FirmwareVersionRange(DataclassMustHaveAtLeastOne):
    """Firmware version range dictionary."""

    min: str | None = None
    max: str | None = None
    min_ver: AwesomeVersion | None = field(default=None, init=False)
    max_ver: AwesomeVersion | None = field(default=None, init=False)

    @override
    def __post_init__(self) -> None:
        """Post dataclass initialization."""
        super().__post_init__()
        if self.min:
            self.min_ver = AwesomeVersion(self.min)
        if self.max:
            self.max_ver = AwesomeVersion(self.max)


@dataclass
class PlatformZwaveDiscoveryInfo:
    """Info discovered from (primary) ZWave Value to create entity."""

    # node to which the value(s) belongs
    node: ZwaveNode
    # the value object itself for primary value
    primary_value: ZwaveValue
    # bool to specify whether state is assumed and events should be fired on value
    # update
    assumed_state: bool
    # the home assistant platform for which an entity should be created
    platform: Platform
    # additional values that need to be watched by entity
    additional_value_ids_to_watch: set[str]
    # whether this discovery info was matched only to suppress the value (no entity
    # created, but the value is consumed so it won't fall through to a generic schema)
    discovery_suppressed: bool = False
    # the endpoint child device (a single endpoint or a group of endpoints) the
    # primary value's entity should live on, or None for the main node device;
    # resolved by the node-ready handler from the device config and discovered values
    endpoint_device: Endpoint | EndpointGroup | None = None


@dataclass
class ZWaveValueDiscoverySchema(DataclassMustHaveAtLeastOne):
    """Z-Wave Value discovery schema.

    The Z-Wave Value must match these conditions.
    Use the Z-Wave specifications to find out the values for these parameters:
    https://github.com/zwave-js/specs/tree/master
    """

    # [optional] the value's command class must match ANY of these values
    command_class: set[int] | None = None
    # [optional] the value's endpoint must match ANY of these values
    endpoint: set[int] | None = None
    # [optional] the value's property must match ANY of these values
    property: set[str | int] | None = None
    # [optional] the value's property name must match ANY of these values
    property_name: set[str] | None = None
    # [optional] the value's property key must match ANY of these values
    property_key: set[str | int | None] | None = None
    # [optional] the value's property key must NOT match ANY of these values
    not_property_key: set[str | int | None] | None = None
    # [optional] the value's metadata_type must match ANY of these values
    type: set[str] | None = None
    # [optional] the value's metadata_readable must match this value
    readable: bool | None = None
    # [optional] the value's metadata_writeable must match this value
    writeable: bool | None = None
    # [optional] the value's states map must include ANY of these key/value pairs
    any_available_states: set[tuple[int, str]] | None = None
    # [optional] the value's states map must include ANY of these keys
    any_available_states_keys: set[int] | None = None
    # [optional] the value's states map must NOT include ANY of these keys
    not_available_states_keys: set[int] | None = None
    # [optional] the value's cc specific map must include ALL of these key/value pairs
    all_available_cc_specific: set[tuple[Any, Any]] | None = None
    # [optional] the value's cc specific map must include ANY of these key/value pairs
    any_available_cc_specific: set[tuple[Any, Any]] | None = None
    # [optional] the value's cc specific map must NOT include ANY of these key/value pairs
    not_any_available_cc_specific: set[tuple[Any, Any]] | None = None
    # [optional] the value's value must match this value
    value: Any | None = None
    # [optional] the value's metadata_stateful must match this value
    stateful: bool | None = None


@dataclass
class ZWaveDiscoverySchema:
    """Z-Wave discovery schema.

    The Z-Wave node and it's (primary) value for an entity must match these conditions.
    Use the Z-Wave specifications to find out the values for these parameters:
    https://github.com/zwave-js/node-zwave-js/tree/master/specs
    """

    # specify the hass platform for which this scheme applies (e.g. light, sensor)
    platform: Platform
    # platform-specific entity description
    entity_description: EntityDescription
    # entity class to use to instantiate the entity
    entity_class: type
    # primary value belonging to this discovery scheme
    primary_value: ZWaveValueDiscoverySchema
    # [optional] template to generate platform specific data to use in setup
    data_template: BaseDiscoverySchemaDataTemplate | None = None
    # [optional] the node's manufacturer_id must match ANY of these values
    manufacturer_id: set[int] | None = None
    # [optional] the node's product_id must match ANY of these values
    product_id: set[int] | None = None
    # [optional] the node's product_type must match ANY of these values
    product_type: set[int] | None = None
    # [optional] the node's firmware_version must be within this range
    firmware_version_range: FirmwareVersionRange | None = None
    # [optional] the node's generic device class must match ANY of these values
    device_class_generic: set[str | int] | None = None
    # [optional] the node's or endpoint's generic device class must NOT match ANY of these values
    not_device_class_generic: set[str | int] | None = None
    # [optional] the node's specific device class must match ANY of these values
    device_class_specific: set[str | int] | None = None
    # [optional] additional values that ALL need to be present
    # on the node for this scheme to pass
    required_values: list[ZWaveValueDiscoverySchema] | None = None
    # [optional] additional values that MAY NOT be present
    # on the node for this scheme to pass
    absent_values: list[ZWaveValueDiscoverySchema] | None = None
    # [optional] the primary value must pass this filter, for conditions
    # that the value schema can't express
    primary_value_filter: Callable[[ZwaveValue], bool] | None = None
    # [optional] bool to specify if this primary value may be discovered
    # by multiple platforms
    allow_multi: bool = False
    # [optional] bool to specify whether state is assumed
    # and events should be fired on value update
    assumed_state: bool = False
    # [optional] if True, a value matching this schema is consumed but produces no
    # entity (used to suppress redundant endpoint values while blocking fallthrough)
    discovery_suppressed: bool = False


@dataclass(kw_only=True)
class ZWaveNodeDiscoverySchema:
    """Z-Wave node discovery schema.

    The Z-Wave node must match these conditions. The entity is for the node,
    not for a Z-Wave value.
    """

    # specify the hass platform for which this scheme applies (e.g. sensor, button)
    platform: Platform
    # entity class to use to instantiate the entity
    entity_class: type
    # the suffix of the entity's unique ID, after the home ID and the node ID
    unique_id_suffix: str
    # [optional] the node's is_controller_node must match this value
    is_controller_node: bool | None = None
    # [optional] platform-specific entity description
    entity_description: EntityDescription | None = None
    # [optional] the node must support ANY of these command classes
    command_class: set[CommandClass] | None = None
    # [optional] the node must pass this filter, for conditions
    # that the other fields can't express
    node_filter: Callable[[Driver, ZwaveNode], bool] | None = None
    # [optional] False: discovered once when the node is added, also when the
    # node is not ready. True: discovered each time the node is ready.
    discover_on_ready: bool = False


@dataclass
class BaseDiscoverySchemaDataTemplate:
    """Base class for discovery schema data templates."""

    static_data: Any | None = None

    def resolve_data(self, value: ZwaveValue) -> Any:
        """Resolve helper class data for a discovered value.

        Can optionally be implemented by subclasses if input data needs to be
        transformed once discovered Value is available.
        """
        return {}

    def values_to_watch(self, resolved_data: Any) -> Iterable[ZwaveValue | None]:
        """Return list of all ZwaveValues resolved by helper that should be watched.

        Should be implemented by subclasses only if there are values to watch.
        """
        return []

    def value_ids_to_watch(self, resolved_data: Any) -> set[str]:
        """Return list of all Value IDs resolved by helper that should be watched.

        Not to be overwritten by subclasses.
        """
        return {val.value_id for val in self.values_to_watch(resolved_data) if val}

    @staticmethod
    def _get_value_from_id(
        node: ZwaveNode, value_id_obj: ZwaveValueID
    ) -> ZwaveValue | ZwaveConfigurationValue | None:
        """Get a ZwaveValue from a node using a ZwaveValueDict."""
        value_id = get_value_id_str(
            node,
            value_id_obj.command_class,
            value_id_obj.property_,
            endpoint=value_id_obj.endpoint,
            property_key=value_id_obj.property_key,
        )
        return node.values.get(value_id)
