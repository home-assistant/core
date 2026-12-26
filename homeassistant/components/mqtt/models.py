"""Models used by multiple MQTT modules."""

from ast import literal_eval
import asyncio
from collections import UserDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
import logging
from typing import TYPE_CHECKING, Any, Required, TypedDict, override

from cryptography.x509 import Certificate
from paho.mqtt.client import MQTTMessage

from homeassistant.const import ATTR_ENTITY_ID, ATTR_NAME, Platform
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    TemplateError,
)
from homeassistant.helpers import template
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.service_info.mqtt import ReceivePayloadType
from homeassistant.helpers.typing import (
    ConfigType,
    DiscoveryInfoType,
    TemplateVarsType,
    Undefined,
    VolSchemaType,
)
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import JSON_DECODE_EXCEPTIONS, json_loads

from .const import DOMAIN, TEMPLATE_ERRORS

if TYPE_CHECKING:
    from .client import MQTT, Subscription
    from .debug_info import TimestampedPublishMessage
    from .device_trigger import Trigger
    from .discovery import MQTTDiscoveryPayload
    from .tag import MQTTTagScanner


class PayloadSentinel(StrEnum):
    """Sentinel for `async_render_with_possible_json_value`."""

    NONE = "none"
    DEFAULT = "default"


MAX_28BIT: int = 268435455


class SubscriptionID:
    """ID generator for wildcard subscriptions."""

    _next_id: int = 2
    _used_ids: set[int]
    _available_ids: set[int]
    _registered_subscriptions: dict[str, int]  # topic, subscription_id

    def __init__(self) -> None:
        """Initialize the Subscription Identifier generator."""
        self._used_ids = set()
        self._available_ids = set()
        self._registered_subscriptions = {}

    def _generate(self, topic: str) -> int:
        """Generate a new subscription ID."""
        if self._available_ids:
            subscription_id = self._available_ids.pop()
            self._used_ids.add(subscription_id)
            self._registered_subscriptions[topic] = subscription_id
            return subscription_id

        subscription_id = self._next_id
        if subscription_id > MAX_28BIT:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="mqtt_max_subscription_id_reached",
            )
        self._used_ids.add(subscription_id)
        self._next_id += 1
        self._registered_subscriptions[topic] = subscription_id
        return subscription_id

    def get_subscription_id(self, topic: str) -> int:
        """Get a registered subscription ID."""
        return self._registered_subscriptions[topic]

    def get_or_generate(self, topic: str) -> int:
        """Get an existing or generate a new subscription ID.

        ID 0 is reserved.
        ID 1 is used for non wildcard topics.
        Generator starts at ID 2.
        """
        if topic in self._registered_subscriptions:
            return self._registered_subscriptions[topic]
        return self._generate(topic)

    def release(self, topic: str) -> None:
        """Release a Subscription Identifier to allow reuse."""
        if (
            (subscription_id := self._registered_subscriptions.pop(topic, None))
            is not None
            and subscription_id
            and subscription_id in self._used_ids
        ):
            self._used_ids.remove(subscription_id)
            self._available_ids.add(subscription_id)


_LOGGER = logging.getLogger(__name__)

ATTR_THIS = "this"

type PublishPayloadType = str | bytes | int | float | None


def convert_outgoing_mqtt_payload(
    payload: PublishPayloadType,
) -> PublishPayloadType:
    """Ensure correct raw MQTT payload is passed as bytes for publishing."""
    if isinstance(payload, str) and payload.startswith(("b'", 'b"')):
        try:
            native_object = literal_eval(payload)
        except ValueError, TypeError, SyntaxError, MemoryError:
            pass
        else:
            if isinstance(native_object, bytes):
                return native_object

    return payload


@dataclass
class PublishMessage:
    """MQTT Message for publishing."""

    topic: str
    payload: PublishPayloadType
    qos: int
    retain: bool


# eq=False so we use the id() of the object for comparison
# since client will only generate one instance of this object
# per messages/subscribed_topic.
@dataclass(slots=True, frozen=True, eq=False)
class ReceiveMessage:
    """MQTT Message received."""

    topic: str
    payload: ReceivePayloadType
    qos: int
    retain: bool
    subscribed_topic: str
    timestamp: float


type MessageCallbackType = Callable[[ReceiveMessage], None]


class SubscriptionDebugInfo(TypedDict):
    """Class for holding subscription debug info."""

    messages: deque[ReceiveMessage]
    count: int
    qos: int


class EntityDebugInfo(TypedDict):
    """Class for holding entity based debug info."""

    subscriptions: dict[str, SubscriptionDebugInfo]
    discovery_data: DiscoveryInfoType
    transmitted: dict[str, dict[str, deque[TimestampedPublishMessage]]]


class TriggerDebugInfo(TypedDict):
    """Class for holding trigger based debug info."""

    device_id: str
    discovery_data: DiscoveryInfoType
    # Only received while an automation uses the trigger
    messages: deque[ReceiveMessage]


class PendingDiscovered(TypedDict):
    """Pending discovered items."""

    pending: deque[MQTTDiscoveryPayload]
    processing: MQTTDiscoveryPayload
    unsub: CALLBACK_TYPE


@dataclass(slots=True, frozen=True)
class KeptDevices:
    """The parent device and child devices a device discovery payload keeps.

    Used to clean up the devices of the components the payload omits.
    """

    # None when the parent device of the payload is not registered
    parent_device_id: str | None
    child_identifiers: frozenset[str]


@dataclass(slots=True, frozen=True)
class DiscoveredDisabledEntity:
    """Discovered entity that is disabled in the entity registry."""

    # Entity registry index (entity_platform, "mqtt", unique_id)
    registry_key: tuple[str, str, str]
    discovery_data: DiscoveryInfoType


class DiscoveredDisabledEntities(UserDict[tuple[str, str], DiscoveredDisabledEntity]):
    """Discovered disabled entities by discovery hash, indexed by registry key."""

    def __init__(self) -> None:
        """Initialize the discovered disabled entities."""
        super().__init__()
        self._discovery_hashes: dict[tuple[str, str, str], tuple[str, str]] = {}

    @override
    def __setitem__(
        self, discovery_hash: tuple[str, str], disabled_entity: DiscoveredDisabledEntity
    ) -> None:
        """Track a disabled entity."""
        if discovery_hash in self.data:
            del self[discovery_hash]
        self.data[discovery_hash] = disabled_entity
        self._discovery_hashes[disabled_entity.registry_key] = discovery_hash

    @override
    def __delitem__(self, discovery_hash: tuple[str, str]) -> None:
        """Stop tracking a disabled entity."""
        registry_key = self.data.pop(discovery_hash).registry_key
        if self._discovery_hashes.get(registry_key) == discovery_hash:
            del self._discovery_hashes[registry_key]

    def get_discovery_hash(
        self, registry_key: tuple[str, str, str]
    ) -> tuple[str, str] | None:
        """Return the discovery hash a disabled entity is tracked with."""
        return self._discovery_hashes.get(registry_key)


class MqttChildDeviceConfig(TypedDict, total=False):
    """Child device config of an MQTT entity."""

    identifiers: Required[str | list[str]]
    name: str


class MqttDiscoveryChildDevice(MqttChildDeviceConfig):
    """Child device with its components in a device discovery payload."""

    components: Required[dict[str, dict[str, Any]]]


class MqttOriginInfo(TypedDict, total=False):
    """Integration info of discovered entity."""

    name: str
    manufacturer: str
    sw_version: str
    hw_version: str
    support_url: str


class MqttCommandTemplateException(ServiceValidationError):
    """Handle MqttCommandTemplate exceptions."""

    _message: str

    def __init__(
        self,
        *args: object,
        base_exception: Exception,
        command_template: str,
        value: PublishPayloadType,
        entity_id: str | None = None,
    ) -> None:
        """Initialize exception."""
        super().__init__(base_exception, *args)
        value_log = str(value)
        self.translation_domain = DOMAIN
        self.translation_key = "command_template_error"
        self.translation_placeholders = {
            "error": str(base_exception),
            "entity_id": str(entity_id),
            "command_template": command_template,
        }
        entity_id_log = "" if entity_id is None else f" for entity '{entity_id}'"
        self._message = (
            f"{type(base_exception).__name__}:"
            f" {base_exception} rendering"
            f" template{entity_id_log}"
            f", template: '{command_template}'"
            f" and payload: {value_log}"
        )

    @override
    def __str__(self) -> str:
        """Return exception message string."""
        return self._message


class MqttCommandTemplate:
    """Class for rendering MQTT payload with command templates."""

    def __init__(
        self,
        command_template: template.Template | None,
        *,
        entity: Entity | None = None,
    ) -> None:
        """Instantiate a command template."""
        self._template_state: template.TemplateStateFromEntityId | None = None
        self._command_template = command_template
        self._entity = entity

    @callback
    def async_render(
        self,
        value: PublishPayloadType = None,
        variables: TemplateVarsType = None,
    ) -> PublishPayloadType:
        """Render or convert the command template with given value or variables."""
        if self._command_template is None:
            return value

        values: dict[str, Any] = {"value": value}
        if self._entity:
            values[ATTR_ENTITY_ID] = self._entity.entity_id
            values[ATTR_NAME] = self._entity.name
            # Created again when the entity_id is changed in place
            if self._command_template.hass is not None and (
                not self._template_state
                or self._template_state.entity_id != self._entity.entity_id
            ):
                self._template_state = template.TemplateStateFromEntityId(
                    self._entity.hass, self._entity.entity_id
                )
            values[ATTR_THIS] = self._template_state

        if variables is not None:
            values.update(variables)
        _LOGGER.debug(
            "Rendering outgoing payload with variables %s and %s",
            values,
            self._command_template,
        )
        try:
            return convert_outgoing_mqtt_payload(
                self._command_template.async_render(values, parse_result=False)
            )
        except TemplateError as exc:
            raise MqttCommandTemplateException(
                base_exception=exc,
                command_template=self._command_template.template,
                value=value,
                entity_id=self._entity.entity_id if self._entity is not None else None,
            ) from exc


class MqttValueTemplateException(TemplateError):
    """Handle MqttValueTemplate exceptions."""

    _message: str

    def __init__(
        self,
        *args: object,
        base_exception: Exception,
        value_template: str,
        default: ReceivePayloadType | PayloadSentinel,
        payload: ReceivePayloadType,
        entity_id: str | None = None,
    ) -> None:
        """Initialize exception."""
        super().__init__(base_exception, *args)
        entity_id_log = "" if entity_id is None else f" for entity '{entity_id}'"
        default_log = str(default)
        default_payload_log = (
            "" if default is PayloadSentinel.NONE else f", default value: {default_log}"
        )
        payload_log = str(payload)
        self._message = (
            f"{type(base_exception).__name__}:"
            f" {base_exception} rendering"
            f" template{entity_id_log}"
            f", template: '{value_template}'"
            f"{default_payload_log}"
            f" and payload: {payload_log}"
        )

    @override
    def __str__(self) -> str:
        """Return exception message string."""
        return self._message


class _LastPayloadJson:
    """The payload parsed last as JSON.

    The client hands every subscriber of a topic the same payload object, so the
    templates of all entities on that topic share one parse. Cleared after each
    message by the client.
    """

    __slots__ = ("parsed", "payload")

    def __init__(self) -> None:
        self.payload: ReceivePayloadType | None = None
        self.parsed: Any = Undefined

    def loads(self, payload: ReceivePayloadType) -> Any | Undefined:
        """Return the payload parsed as JSON, Undefined if it is not JSON."""
        if payload is self.payload:
            return self.parsed
        parsed: Any
        try:
            parsed = json_loads(payload)
        except JSON_DECODE_EXCEPTIONS:
            parsed = Undefined
        # A bytearray can change in place, so it is never kept.
        if not isinstance(payload, bytearray):
            self.payload = payload
            self.parsed = parsed
        return parsed

    def clear(self) -> None:
        """Drop the payload and its parse."""
        self.payload = None
        self.parsed = Undefined


LAST_PAYLOAD_JSON = _LastPayloadJson()


class MqttValueTemplate:
    """Class for rendering MQTT value template with possible json values."""

    def __init__(
        self,
        value_template: template.Template | None,
        *,
        entity: Entity | None = None,
        config_attributes: TemplateVarsType = None,
    ) -> None:
        """Instantiate a value template."""
        self._template_state: template.TemplateStateFromEntityId | None = None
        self._value_template = value_template
        self._config_attributes = config_attributes
        self._entity = entity

    @callback
    def async_render_with_possible_json_value(
        self,
        payload: ReceivePayloadType,
        default: ReceivePayloadType | PayloadSentinel = PayloadSentinel.NONE,
        variables: TemplateVarsType = None,
    ) -> ReceivePayloadType:
        """Render with possible json value or pass-though a received MQTT value."""
        rendered_payload: ReceivePayloadType

        if self._value_template is None:
            return payload

        value_json = (
            Undefined
            if self._value_template.is_static
            else LAST_PAYLOAD_JSON.loads(payload)
        )
        values: dict[str, Any] = {}

        if variables is not None:
            values.update(variables)

        if self._config_attributes is not None:
            values.update(self._config_attributes)

        if self._entity:
            values[ATTR_ENTITY_ID] = self._entity.entity_id
            values[ATTR_NAME] = self._entity.name
            # Created again when the entity_id is changed in place
            if (
                not self._template_state
                or self._template_state.entity_id != self._entity.entity_id
            ):
                self._template_state = template.TemplateStateFromEntityId(
                    self._value_template.hass, self._entity.entity_id
                )
            values[ATTR_THIS] = self._template_state

        if default is PayloadSentinel.NONE:
            _LOGGER.debug(
                "Rendering incoming payload '%s' with variables %s and %s",
                payload,
                values,
                self._value_template,
            )
            try:
                rendered_payload = (
                    self._value_template.async_render_with_possible_json_value(
                        payload, variables=values, value_json=value_json
                    )
                )
            except TEMPLATE_ERRORS as exc:
                raise MqttValueTemplateException(
                    base_exception=exc,
                    value_template=self._value_template.template,
                    default=default,
                    payload=payload,
                    entity_id=self._entity.entity_id if self._entity else None,
                ) from exc
            return rendered_payload  # type: ignore[no-any-return]

        _LOGGER.debug(
            (
                "Rendering incoming payload '%s' with variables %s with default value"
                " '%s' and %s"
            ),
            payload,
            values,
            default,
            self._value_template,
        )
        try:
            rendered_payload = (
                self._value_template.async_render_with_possible_json_value(
                    payload, default, variables=values, value_json=value_json
                )
            )
        except TEMPLATE_ERRORS as exc:
            raise MqttValueTemplateException(
                base_exception=exc,
                value_template=self._value_template.template,
                default=default,
                payload=payload,
                entity_id=self._entity.entity_id if self._entity else None,
            ) from exc
        return rendered_payload  # type: ignore[no-any-return]


class EntityTopicState:
    """Manage entity state write requests for subscribed topics."""

    def __init__(self) -> None:
        """Register topic."""
        self.subscribe_calls: dict[str, Entity] = {}

    @callback
    def process_write_state_requests(self, msg: MQTTMessage) -> None:
        """Process the write state requests."""
        while self.subscribe_calls:
            entity_id, entity = self.subscribe_calls.popitem()
            try:
                entity.async_write_ha_state()
            except ValueError as exc:
                _LOGGER.error(
                    "Value error while updating state of %s, topic: "
                    "'%s' with payload: %s: %s",
                    entity_id,
                    msg.topic,
                    msg.payload,
                    exc,
                )
            except Exception:
                _LOGGER.exception(
                    "Exception raised while updating state of %s, topic: "
                    "'%s' with payload: %s",
                    entity_id,
                    msg.topic,
                    msg.payload,
                )

    @callback
    def write_state_request(self, entity: Entity) -> None:
        """Register write state request."""
        self.subscribe_calls[entity.entity_id] = entity


@dataclass
class MqttData:
    """Keep the MQTT entry data."""

    client: MQTT
    config: list[ConfigType]
    # The client certificate that was loaded when the client was set up
    client_certificate: Certificate | None = None
    debug_info_entities: dict[str, EntityDebugInfo] = field(default_factory=dict)
    debug_info_triggers: dict[tuple[str, str], TriggerDebugInfo] = field(
        default_factory=dict
    )
    device_triggers: dict[str, Trigger] = field(default_factory=dict)
    data_config_flow_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Attribute `discovery_discovered_and_disabled` maps a discovery hash to
    # the disabled entity, so it can be cleaned up when an empty payload
    # is received on the topic it was discovered on.
    discovery_discovered_and_disabled: DiscoveredDisabledEntities = field(
        default_factory=DiscoveredDisabledEntities
    )
    # Maps a discovery hash to the discovery data the component keeps up to date
    discovery_already_discovered: dict[tuple[str, str], DiscoveryInfoType] = field(
        default_factory=dict
    )
    discovery_pending_discovered: dict[tuple[str, str], PendingDiscovered] = field(
        default_factory=dict
    )
    discovery_registry_hooks: dict[tuple[str, str], CALLBACK_TYPE] = field(
        default_factory=dict
    )
    discovery_unsubscribe: list[CALLBACK_TYPE] = field(default_factory=list)
    integration_unsubscribe: dict[str, CALLBACK_TYPE] = field(default_factory=dict)
    last_discovery: float = 0.0
    platforms_loaded: set[Platform | str] = field(default_factory=set)
    reload_dispatchers: list[CALLBACK_TYPE] = field(default_factory=list)
    reload_handlers: dict[str, CALLBACK_TYPE] = field(default_factory=dict)
    reload_schema: dict[str, VolSchemaType] = field(default_factory=dict)
    state_write_requests: EntityTopicState = field(default_factory=EntityTopicState)
    subscriptions_to_restore: set[Subscription] = field(default_factory=set)
    tags: dict[str | None, dict[str, MQTTTagScanner]] = field(default_factory=dict)
    subscription_id_generator: SubscriptionID = field(default_factory=SubscriptionID)
    # Entry data at the time the unix socket was replaced by the network
    socket_fallback: dict[str, Any] | None = None


@dataclass(slots=True)
class MqttComponentConfig:
    """(component, object_id, node_id, discovery_payload)."""

    component: str
    object_id: str
    node_id: str | None
    discovery_payload: MQTTDiscoveryPayload


class MessageExpiryInterval(TypedDict, total=False):
    """Hold the Message Expiry Interval."""

    days: float
    hours: float
    minutes: float
    seconds: float


class DeviceMqttOptions(TypedDict, total=False):
    """Hold the shared MQTT specific options for an MQTT device."""

    qos: int
    message_expiry_interval: MessageExpiryInterval


class MqttDeviceData(TypedDict, total=False):
    """Hold the data for an MQTT device."""

    name: str
    identifiers: str
    configuration_url: str
    sw_version: str
    hw_version: str
    model: str
    model_id: str
    mqtt_settings: DeviceMqttOptions


class MqttAvailabilityData(TypedDict, total=False):
    """Hold the availability configuration for a device."""

    availability_topic: str
    availability_template: str
    payload_available: str
    payload_not_available: str


class MqttSubentryData(TypedDict, total=False):
    """Hold the data for a MQTT subentry."""

    device: MqttDeviceData
    components: dict[str, dict[str, Any]]
    availability: MqttAvailabilityData


DATA_MQTT: HassKey[MqttData] = HassKey("mqtt")
DATA_MQTT_AVAILABLE: HassKey[asyncio.Future[bool]] = HassKey("mqtt_client_available")
