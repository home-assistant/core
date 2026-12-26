"""MQTT (entity) component mixins and helpers."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Coroutine
from functools import partial
import hashlib
import logging
from typing import TYPE_CHECKING, Any, Protocol, cast, final, override

import probatio

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_DEVICE,
    CONF_ENTITY_CATEGORY,
    CONF_ICON,
    CONF_MODEL,
    CONF_MODEL_ID,
    CONF_NAME,
    CONF_UNIQUE_ID,
    CONF_UNIT_OF_MEASUREMENT,
    CONF_VALUE_TEMPLATE,
    EntityCapabilityAttribute,
    EntityStateAttribute,
)
from homeassistant.core import Event, HassJobType, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import (
    ChildDeviceInfo,
    DeviceEntry,
    DeviceInfo,
    EventDeviceRegistryUpdatedData,
)
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity import Entity, async_generate_entity_id
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.event import (
    async_track_device_registry_updated_event,
    async_track_entity_registry_updated_event,
)
from homeassistant.helpers.group import IntegrationSpecificGroup
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.service_info.mqtt import ReceivePayloadType
from homeassistant.helpers.typing import (
    ConfigType,
    DiscoveryInfoType,
    Undefined,
    VolSchemaType,
)
from homeassistant.util.json import json_loads
from homeassistant.util.yaml import dump as yaml_dump

from . import debug_info, subscription
from .client import async_publish
from .const import (
    ATTR_DISCOVERY_HASH,
    ATTR_DISCOVERY_PAYLOAD,
    ATTR_DISCOVERY_TOPIC,
    ATTR_DISCOVERY_UPDATE_REJECTED,
    AVAILABILITY_ALL,
    AVAILABILITY_ANY,
    CONF_AVAILABILITY,
    CONF_AVAILABILITY_MODE,
    CONF_AVAILABILITY_TEMPLATE,
    CONF_AVAILABILITY_TOPIC,
    CONF_CHILD_DEVICE,
    CONF_CONFIGURATION_URL,
    CONF_CONNECTIONS,
    CONF_DEFAULT_ENTITY_ID,
    CONF_ENABLED_BY_DEFAULT,
    CONF_ENCODING,
    CONF_ENTITY_PICTURE,
    CONF_GROUP,
    CONF_HW_VERSION,
    CONF_IDENTIFIERS,
    CONF_JSON_ATTRS_TEMPLATE,
    CONF_JSON_ATTRS_TOPIC,
    CONF_MANUFACTURER,
    CONF_MESSAGE_EXPIRY_INTERVAL,
    CONF_ORIGIN,
    CONF_PAYLOAD_AVAILABLE,
    CONF_PAYLOAD_NOT_AVAILABLE,
    CONF_QOS,
    CONF_RETAIN,
    CONF_SCHEMA,
    CONF_SERIAL_NUMBER,
    CONF_SUGGESTED_AREA,
    CONF_SW_VERSION,
    CONF_TOPIC,
    CONF_VIA_DEVICE,
    CONF_VISIBLE_BY_DEFAULT,
    DOMAIN,
    INVALID_PLATFORM_CONFIG_ISSUE_PREFIX,
    MQTT_CONNECTION_STATE,
)
from .debug_info import log_message
from .discovery import (
    MQTT_DISCOVERY_DONE,
    MQTT_DISCOVERY_NEW,
    MQTT_DISCOVERY_UPDATED,
    MQTTDiscoveryPayload,
    clear_discovery_hash,
    get_origin_log_string,
    get_origin_support_url,
    set_discovery_hash,
)
from .models import (
    DATA_MQTT,
    DiscoveredDisabledEntity,
    KeptDevices,
    MessageCallbackType,
    MqttSubentryData,
    MqttValueTemplate,
    MqttValueTemplateException,
    PublishPayloadType,
    ReceiveMessage,
)
from .schemas import validate_child_device_has_unique_id
from .subscription import (
    EntitySubscription,
    async_prepare_subscribe_topics,
    async_subscribe_topics_internal,
    async_unsubscribe_topics,
)
from .util import (
    async_cleanup_device_registry,
    async_cleanup_removed_component_device,
    learn_more_url,
    mqtt_config_entry_enabled,
)

_LOGGER = logging.getLogger(__name__)

MQTT_ATTRIBUTES_BLOCKED = {
    "available",
    "device_info",
    "entity_category",
    "entity_id",
    "entity_registry_enabled_default",
    "extra_state_attributes",
    "force_update",
    "should_poll",
    "state",
    "unique_id",
    EntityCapabilityAttribute.GROUP_ENTITIES,
    EntityStateAttribute.ASSUMED_STATE,
    EntityStateAttribute.DEVICE_CLASS,
    EntityStateAttribute.ENTITY_PICTURE,
    EntityStateAttribute.FRIENDLY_NAME,
    EntityStateAttribute.ICON,
    EntityStateAttribute.SUPPORTED_FEATURES,
    EntityStateAttribute.UNIT_OF_MEASUREMENT,
}

PUBLISH_KWARGS = (CONF_MESSAGE_EXPIRY_INTERVAL,)


@callback
def async_handle_schema_error(
    discovery_payload: MQTTDiscoveryPayload, err: probatio.Invalid
) -> None:
    """Help handling schema errors on MQTT discovery messages."""
    discovery_topic: str = discovery_payload.discovery_data[ATTR_DISCOVERY_TOPIC]
    _LOGGER.error(
        "Error '%s' when processing MQTT discovery message topic: '%s', message: '%s'",
        err,
        discovery_topic,
        discovery_payload,
    )


def _log_device_info_error(err: dr.DeviceInfoError) -> None:
    """Log a device that could not be registered."""
    _LOGGER.warning("Unable to register MQTT device: %s", err)


def _handle_discovery_failure(
    hass: HomeAssistant,
    discovery_payload: MQTTDiscoveryPayload,
) -> None:
    """Handle discovery failure."""
    discovery_hash = discovery_payload.discovery_data[ATTR_DISCOVERY_HASH]
    clear_discovery_hash(hass, discovery_hash)
    async_dispatcher_send(hass, MQTT_DISCOVERY_DONE.format(*discovery_hash), None)


@callback
def _async_is_unique_id_of_other_disabled_entity(
    hass: HomeAssistant,
    domain: str,
    config: DiscoveryInfoType,
    discovery_payload: MQTTDiscoveryPayload,
) -> bool:
    """Return True if a disabled entity discovered on another topic has the unique ID.

    A disabled entity is not loaded, so the entity platform does not detect its
    unique ID is used again, and the discoveries would take over the entity
    registry entry from each other.
    """
    if (unique_id := config.get(CONF_UNIQUE_ID)) is None:
        return False
    registry_key = (domain, DOMAIN, unique_id)
    discovered_and_disabled = hass.data[DATA_MQTT].discovery_discovered_and_disabled
    discovery_data = discovery_payload.discovery_data
    if (
        other_discovery_hash := discovered_and_disabled.get_discovery_hash(registry_key)
    ) is None or other_discovery_hash == discovery_data[ATTR_DISCOVERY_HASH]:
        return False
    entity_registry = er.async_get(hass)
    if (
        entity_id := entity_registry.async_get_entity_id(*registry_key)
    ) is None or not entity_registry.entities[entity_id].disabled:
        return False
    other_discovery_data = discovered_and_disabled[other_discovery_hash].discovery_data
    _LOGGER.error(
        "Ignoring discovered %s on topic %s%s, unique ID '%s' is already used by "
        "disabled entity %s which was discovered on topic %s%s; to resolve the "
        "duplicate unique ID, publish an empty retained payload to at least one "
        "of these discovery topics",
        domain,
        discovery_data[ATTR_DISCOVERY_TOPIC],
        get_origin_log_string(discovery_payload, include_url=False),
        unique_id,
        entity_id,
        other_discovery_data[ATTR_DISCOVERY_TOPIC],
        get_origin_log_string(
            other_discovery_data[ATTR_DISCOVERY_PAYLOAD], include_url=False
        ),
    )
    return True


def _verify_mqtt_config_entry_enabled_for_discovery(
    hass: HomeAssistant, domain: str, discovery_payload: MQTTDiscoveryPayload
) -> bool:
    """Verify MQTT config entry is enabled or log warning."""
    if not mqtt_config_entry_enabled(hass):
        _LOGGER.warning(
            (
                "MQTT integration is disabled, skipping setup of discovered item "
                "MQTT %s, payload %s"
            ),
            domain,
            discovery_payload,
        )
        return False
    return True


class _SetupNonEntityHelperCallbackProtocol(Protocol):
    """Callback protocol for async_setup in async_setup_non_entity_entry_helper."""

    async def __call__(
        self, config: ConfigType, discovery_data: DiscoveryInfoType
    ) -> None: ...


@callback
def async_setup_non_entity_entry_helper(
    hass: HomeAssistant,
    domain: str,
    async_setup: _SetupNonEntityHelperCallbackProtocol,
    discovery_schema: probatio.Schema,
) -> None:
    """Set up automation or tag creation dynamically through MQTT discovery."""
    mqtt_data = hass.data[DATA_MQTT]

    async def _async_setup_non_entity_entry_from_discovery(
        discovery_payload: MQTTDiscoveryPayload,
    ) -> None:
        """Set up an MQTT entity, automation or tag from discovery."""
        if not _verify_mqtt_config_entry_enabled_for_discovery(
            hass, domain, discovery_payload
        ):
            return
        try:
            config: ConfigType = discovery_schema(discovery_payload)
            await async_setup(config, discovery_data=discovery_payload.discovery_data)
        except probatio.Invalid as err:
            _handle_discovery_failure(hass, discovery_payload)
            async_handle_schema_error(discovery_payload, err)
        except dr.DeviceInfoError as err:
            _handle_discovery_failure(hass, discovery_payload)
            _log_device_info_error(err)
        except Exception:
            _handle_discovery_failure(hass, discovery_payload)
            raise

    mqtt_data.reload_dispatchers.append(
        async_dispatcher_connect(
            hass,
            MQTT_DISCOVERY_NEW.format(domain, "mqtt"),
            _async_setup_non_entity_entry_from_discovery,
        )
    )


@callback
def async_setup_entity_entry_helper(  # noqa: C901
    hass: HomeAssistant,
    entry: ConfigEntry,
    entity_class: type[MqttEntity] | None,
    domain: str,
    async_add_entities: AddConfigEntryEntitiesCallback,
    discovery_schema: VolSchemaType,
    platform_schema_modern: VolSchemaType,
    schema_class_mapping: dict[str, type[MqttEntity]] | None = None,
) -> None:
    """Set up entity creation dynamically through MQTT discovery."""
    mqtt_data = hass.data[DATA_MQTT]
    platform = async_get_current_platform()
    # The child device check needs the whole config, a validator wrapped around
    # MQTT_ENTITY_COMMON_SCHEMA is not kept by the platform schemas that extend it
    discovery_schema = probatio.All(
        discovery_schema, validate_child_device_has_unique_id
    )
    platform_schema_modern = probatio.All(
        platform_schema_modern, validate_child_device_has_unique_id
    )

    async def _async_add_discovered_entity(
        entity: MqttEntity, discovery_data: DiscoveryInfoType
    ) -> None:
        """Add a discovered entity and acknowledge the discovery once done.

        The discovery is acknowledged only after async_add_entities returns, i.e.
        after the entity wrote its initial state on success or the add was
        aborted. This keeps a queued update for the same discovery hash from
        draining into an entity that is not yet in the state machine.
        """
        try:
            await platform.async_add_entities([entity])
        finally:
            send_discovery_done(hass, discovery_data)

    @callback
    def _async_migrate_subentry(
        config: dict[str, Any], raw_config: dict[str, Any], migration_type: str
    ) -> bool:
        """Start a repair flow to allow migration of MQTT device subentries.

        If a YAML config or discovery is detected using the ID
        of an existing mqtt subentry, and exported configuration is detected,
        and a repair flow is offered to migrate the subentry.
        """
        if (
            CONF_DEVICE in config
            and CONF_IDENTIFIERS in config[CONF_DEVICE]
            and config[CONF_DEVICE][CONF_IDENTIFIERS]
            and (subentry_id := config[CONF_DEVICE][CONF_IDENTIFIERS][0])
            in entry.subentries
        ):
            name: str = config[CONF_DEVICE].get(CONF_NAME, "-")
            if migration_type == "subentry_migration_yaml":
                _LOGGER.info(
                    "Starting migration repair flow for MQTT subentry %s "
                    "for migration to YAML config: %s",
                    subentry_id,
                    raw_config,
                )
            elif migration_type == "subentry_migration_discovery":
                _LOGGER.info(
                    "Starting migration repair flow for MQTT subentry %s "
                    "for migration to configuration via MQTT discovery: %s",
                    subentry_id,
                    raw_config,
                )
            async_create_issue(
                hass,
                DOMAIN,
                subentry_id,
                config_entry_id=entry.entry_id,
                config_subentry_id=subentry_id,
                issue_domain=DOMAIN,
                is_fixable=True,
                severity=IssueSeverity.WARNING,
                learn_more_url=learn_more_url(domain),
                data={
                    "entry_id": entry.entry_id,
                    "subentry_id": subentry_id,
                    "name": name,
                },
                translation_placeholders={"name": name},
                translation_key=migration_type,
            )
            return True

        return False

    @callback
    def _async_setup_entity_entry_from_discovery(
        discovery_payload: MQTTDiscoveryPayload,
    ) -> None:
        """Set up an MQTT entity from discovery."""
        nonlocal entity_class
        if not _verify_mqtt_config_entry_enabled_for_discovery(
            hass, domain, discovery_payload
        ):
            return
        try:
            config: DiscoveryInfoType = discovery_schema(discovery_payload)
            if schema_class_mapping is not None:
                entity_class = schema_class_mapping[config[CONF_SCHEMA]]
            if TYPE_CHECKING:
                assert entity_class is not None
            if _async_migrate_subentry(
                config, discovery_payload, "subentry_migration_discovery"
            ):
                _handle_discovery_failure(hass, discovery_payload)
                _LOGGER.debug(
                    "MQTT discovery skipped, as device exists in subentry, "
                    "and repair flow must be completed first"
                )
            elif _async_is_unique_id_of_other_disabled_entity(
                hass, domain, config, discovery_payload
            ):
                _handle_discovery_failure(hass, discovery_payload)
            else:
                entity = entity_class(
                    hass, config, entry, discovery_payload.discovery_data
                )
                entity.async_register_device_on_add()
                entry.async_create_task(
                    hass,
                    _async_add_discovered_entity(
                        entity, discovery_payload.discovery_data
                    ),
                    f"mqtt add discovered {domain} entity",
                    eager_start=True,
                )
        except probatio.Invalid as err:
            _handle_discovery_failure(hass, discovery_payload)
            async_handle_schema_error(discovery_payload, err)
        except Exception:
            _handle_discovery_failure(hass, discovery_payload)
            raise

    mqtt_data.reload_dispatchers.append(
        async_dispatcher_connect(
            hass,
            MQTT_DISCOVERY_NEW.format(domain, "mqtt"),
            _async_setup_entity_entry_from_discovery,
        )
    )

    @callback
    def _async_setup_entities() -> None:
        """Set up MQTT items from subentries and configuration.yaml."""
        nonlocal entity_class
        mqtt_data = hass.data[DATA_MQTT]
        config_yaml = mqtt_data.config
        yaml_configs: list[ConfigType] = [
            config
            for config_item in config_yaml
            for config_domain, configs in config_item.items()
            for config in configs
            if config_domain == domain
        ]
        # process subentry entity setup
        for config_subentry_id, subentry in entry.subentries.items():
            subentry_data = cast(MqttSubentryData, subentry.data)
            availability_config = subentry_data.get("availability", {})
            subentry_entities: list[Entity] = []
            device_config = subentry_data["device"].copy()
            device_mqtt_options = device_config.pop("mqtt_settings", {})
            device_config["identifiers"] = config_subentry_id
            for component_id, component_data in subentry_data["components"].items():
                if component_data["platform"] != domain:
                    continue
                component_config: dict[str, Any] = component_data.copy()
                component_config[CONF_UNIQUE_ID] = (
                    f"{config_subentry_id}_{component_id}"
                )
                component_config[CONF_DEVICE] = device_config
                component_config.pop("platform")
                component_config.update(availability_config)
                component_config.update(device_mqtt_options)
                if (
                    CONF_ENTITY_CATEGORY in component_config
                    and component_config[CONF_ENTITY_CATEGORY] is None
                ):
                    component_config.pop(CONF_ENTITY_CATEGORY)
                if component_config.get(CONF_UNIT_OF_MEASUREMENT) == "None":
                    component_config.pop(CONF_UNIT_OF_MEASUREMENT)

                try:
                    config = platform_schema_modern(component_config)
                    if schema_class_mapping is not None:
                        entity_class = schema_class_mapping[config[CONF_SCHEMA]]
                    if TYPE_CHECKING:
                        assert entity_class is not None
                    subentry_entities.append(entity_class(hass, config, entry, None))
                except probatio.Invalid as exc:
                    _LOGGER.error(
                        "Schema violation occurred when trying to set up "
                        "entity from subentry %s %s %s: %s",
                        config_subentry_id,
                        subentry.title,
                        subentry.data,
                        exc,
                    )

            async_add_entities(subentry_entities, config_subentry_id=config_subentry_id)

        entities: list[Entity] = []
        for yaml_config in yaml_configs:
            try:
                config = platform_schema_modern(yaml_config)
                if schema_class_mapping is not None:
                    entity_class = schema_class_mapping[config[CONF_SCHEMA]]
                if TYPE_CHECKING:
                    assert entity_class is not None
                if _async_migrate_subentry(
                    config, yaml_config, "subentry_migration_yaml"
                ):
                    continue

                entity = entity_class(hass, config, entry, None)
                entity.async_register_device_on_add()
                entities.append(entity)
            except probatio.Invalid as exc:
                error = str(exc)
                config_file = getattr(yaml_config, "__config_file__", "?")
                line = getattr(yaml_config, "__line__", "?")
                yaml_config_str = yaml_dump(yaml_config)
                # A stable id lets a reload keep a still invalid item's issue
                digest = hashlib.sha256(
                    f"{domain}\n{yaml_config_str}".encode()
                ).hexdigest()[:16]
                issue_id = f"{INVALID_PLATFORM_CONFIG_ISSUE_PREFIX}{digest}"
                async_create_issue(
                    hass,
                    DOMAIN,
                    issue_id,
                    config_entry_id=entry.entry_id,
                    issue_domain=domain,
                    is_fixable=False,
                    severity=IssueSeverity.ERROR,
                    learn_more_url=learn_more_url(domain),
                    translation_placeholders={
                        "domain": domain,
                        "config_file": config_file,
                        "line": line,
                        "config": yaml_config_str,
                        "error": error,
                    },
                    translation_key="invalid_platform_config",
                )
                _LOGGER.error(
                    "%s for manually configured MQTT %s item, in %s, line %s Got %s",
                    error,
                    domain,
                    config_file,
                    line,
                    yaml_config,
                )

        async_add_entities(entities)

    # When reloading we check manual configured items against the schema
    # before reloading
    mqtt_data.reload_schema[domain] = platform_schema_modern
    # discover manual configured MQTT items
    mqtt_data.reload_handlers[domain] = _async_setup_entities
    _async_setup_entities()


class MqttAttributesMixin(Entity):
    """Mixin used for platforms that support JSON attributes and group entities."""

    _attributes_extra_blocked: frozenset[str] = frozenset()
    _attr_tpl: Callable[[ReceivePayloadType], ReceivePayloadType] | None = None
    _message_callback: Callable[
        [MessageCallbackType, set[str] | None, ReceiveMessage], None
    ]
    _process_update_extra_state_attributes: Callable[[dict[str, Any]], None]
    group: IntegrationSpecificGroup | None

    def __init__(self, config: ConfigType) -> None:
        """Initialize the JSON attributes and handle group entities."""
        self._attributes_sub_state: dict[str, EntitySubscription] = {}
        if CONF_GROUP in config:
            self.group = IntegrationSpecificGroup(self, config[CONF_GROUP])
        self._attributes_config = config

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe MQTT events."""
        await super().async_added_to_hass()
        self._attributes_prepare_subscribe_topics()
        self._attributes_subscribe_topics()

    def attributes_prepare_discovery_update(self, config: DiscoveryInfoType) -> None:
        """Handle updated discovery message."""
        if CONF_GROUP in config:
            if self.group is not None:
                self.group.member_unique_ids = config[CONF_GROUP]
            else:
                _LOGGER.info(
                    "Group member update received for entity %s, "
                    "but this entity was not initialized with the `group` option. "
                    "Reload the MQTT integration or restart Home Assistant to activate",
                    self.entity_id,
                )

        self._attributes_config = config
        self._attributes_prepare_subscribe_topics()

    async def attributes_discovery_update(self, config: DiscoveryInfoType) -> None:
        """Handle updated discovery message."""
        self._attributes_subscribe_topics()

    def _attributes_prepare_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        if template := self._attributes_config.get(CONF_JSON_ATTRS_TEMPLATE):
            self._attr_tpl = MqttValueTemplate(
                template, entity=self
            ).async_render_with_possible_json_value
        self._attributes_sub_state = async_prepare_subscribe_topics(
            self.hass,
            self._attributes_sub_state,
            {
                CONF_JSON_ATTRS_TOPIC: {
                    "topic": self._attributes_config.get(CONF_JSON_ATTRS_TOPIC),
                    "msg_callback": partial(
                        self._message_callback,
                        self._attributes_message_received,
                        {
                            "_attr_extra_state_attributes",
                            "_attr_in_zones",
                            "_attr_location_accuracy",
                            "_attr_latitude",
                            "_attr_location_name",
                            "_attr_longitude",
                        },
                    ),
                    "entity_id": self.entity_id,
                    "qos": self._attributes_config.get(CONF_QOS),
                    "encoding": self._attributes_config[CONF_ENCODING] or None,
                    "job_type": HassJobType.Callback,
                }
            },
        )

    @callback
    def _attributes_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        async_subscribe_topics_internal(self.hass, self._attributes_sub_state)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe when removed."""
        self._attributes_sub_state = async_unsubscribe_topics(
            self.hass, self._attributes_sub_state
        )
        await super().async_will_remove_from_hass()

    @callback
    def _attributes_message_received(self, msg: ReceiveMessage) -> None:
        """Update extra state attributes."""
        payload = (
            self._attr_tpl(msg.payload) if self._attr_tpl is not None else msg.payload
        )
        try:
            json_dict = json_loads(payload) if isinstance(payload, str) else None
        except ValueError:
            _LOGGER.warning("Erroneous JSON: %s", payload)
        else:
            if isinstance(json_dict, dict):
                filtered_dict: dict[str, Any] = {
                    k: v
                    for k, v in json_dict.items()
                    if k not in MQTT_ATTRIBUTES_BLOCKED
                    and k not in self._attributes_extra_blocked
                }
                if hasattr(self, "_process_update_extra_state_attributes"):
                    self._process_update_extra_state_attributes(filtered_dict)
                else:
                    self._attr_extra_state_attributes = filtered_dict

            else:
                _LOGGER.warning("JSON result was not a dictionary")


class MqttAvailabilityMixin(Entity):
    """Mixin used for platforms that report availability."""

    _message_callback: Callable[
        [MessageCallbackType, set[str] | None, ReceiveMessage], None
    ]

    def __init__(self, config: ConfigType) -> None:
        """Initialize the availability mixin."""
        self._availability_sub_state: dict[str, EntitySubscription] = {}
        self._available: dict[str, str | bool] = {}
        self._available_latest: bool = False
        self._availability_setup_from_config(config)

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe MQTT events."""
        await super().async_added_to_hass()
        self._availability_prepare_subscribe_topics()
        self._availability_subscribe_topics()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                MQTT_CONNECTION_STATE,
                self.async_mqtt_connection_state_changed,
            )
        )

    def availability_prepare_discovery_update(self, config: DiscoveryInfoType) -> None:
        """Handle updated discovery message."""
        self._availability_setup_from_config(config)
        self._availability_prepare_subscribe_topics()

    async def availability_discovery_update(self, config: DiscoveryInfoType) -> None:
        """Handle updated discovery message."""
        self._availability_subscribe_topics()

    def _availability_setup_from_config(self, config: ConfigType) -> None:
        """(Re)Setup."""
        self._avail_topics: dict[str, dict[str, Any]] = {}
        if CONF_AVAILABILITY_TOPIC in config:
            self._avail_topics[config[CONF_AVAILABILITY_TOPIC]] = {
                CONF_PAYLOAD_AVAILABLE: config[CONF_PAYLOAD_AVAILABLE],
                CONF_PAYLOAD_NOT_AVAILABLE: config[CONF_PAYLOAD_NOT_AVAILABLE],
                CONF_AVAILABILITY_TEMPLATE: config.get(CONF_AVAILABILITY_TEMPLATE),
            }

        if CONF_AVAILABILITY in config:
            avail: dict[str, Any]
            for avail in config[CONF_AVAILABILITY]:
                self._avail_topics[avail[CONF_TOPIC]] = {
                    CONF_PAYLOAD_AVAILABLE: avail[CONF_PAYLOAD_AVAILABLE],
                    CONF_PAYLOAD_NOT_AVAILABLE: avail[CONF_PAYLOAD_NOT_AVAILABLE],
                    CONF_AVAILABILITY_TEMPLATE: avail.get(CONF_VALUE_TEMPLATE),
                }

        for avail_topic_conf in self._avail_topics.values():
            if template := avail_topic_conf[CONF_AVAILABILITY_TEMPLATE]:
                avail_topic_conf[CONF_AVAILABILITY_TEMPLATE] = MqttValueTemplate(
                    template, entity=self
                ).async_render_with_possible_json_value

        self._avail_config = config

    def _availability_prepare_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        self._available = {
            topic: (self._available.get(topic, False)) for topic in self._avail_topics
        }
        topics: dict[str, dict[str, Any]] = {
            f"availability_{topic}": {
                "topic": topic,
                "msg_callback": partial(
                    self._message_callback,
                    self._availability_message_received,
                    {"available"},
                ),
                "entity_id": self.entity_id,
                "qos": self._avail_config[CONF_QOS],
                "encoding": self._avail_config[CONF_ENCODING] or None,
                "job_type": HassJobType.Callback,
            }
            for topic in self._avail_topics
        }

        self._availability_sub_state = async_prepare_subscribe_topics(
            self.hass,
            self._availability_sub_state,
            topics,
        )

    @callback
    def _availability_message_received(self, msg: ReceiveMessage) -> None:
        """Handle a new received MQTT availability message."""
        topic = msg.topic
        avail_topic = self._avail_topics[topic]
        template = avail_topic[CONF_AVAILABILITY_TEMPLATE]
        payload = template(msg.payload) if template else msg.payload

        if payload == avail_topic[CONF_PAYLOAD_AVAILABLE]:
            self._available[topic] = True
            self._available_latest = True
        elif payload == avail_topic[CONF_PAYLOAD_NOT_AVAILABLE]:
            self._available[topic] = False
            self._available_latest = False

    @callback
    def _availability_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        async_subscribe_topics_internal(self.hass, self._availability_sub_state)

    @callback
    def async_mqtt_connection_state_changed(self, state: bool) -> None:
        """Update state on connection/disconnection to MQTT broker."""
        if not self.hass.is_stopping:
            self.async_write_ha_state()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe when removed."""
        self._availability_sub_state = async_unsubscribe_topics(
            self.hass, self._availability_sub_state
        )
        await super().async_will_remove_from_hass()

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        mqtt_data = self.hass.data[DATA_MQTT]
        client = mqtt_data.client
        if not client.connected and not self.hass.is_stopping:
            return False
        if not self._avail_topics:
            return True
        if self._avail_config[CONF_AVAILABILITY_MODE] == AVAILABILITY_ALL:
            return all(self._available.values())
        if self._avail_config[CONF_AVAILABILITY_MODE] == AVAILABILITY_ANY:
            return any(self._available.values())
        return self._available_latest


def get_discovery_hash(discovery_data: DiscoveryInfoType) -> tuple[str, str]:
    """Get the discovery hash from the discovery data."""
    discovery_hash: tuple[str, str] = discovery_data[ATTR_DISCOVERY_HASH]
    return discovery_hash


def send_discovery_done(hass: HomeAssistant, discovery_data: DiscoveryInfoType) -> None:
    """Acknowledge a discovery message has been handled."""
    discovery_hash = get_discovery_hash(discovery_data)
    async_dispatcher_send(hass, MQTT_DISCOVERY_DONE.format(*discovery_hash), None)


def stop_discovery_updates(
    hass: HomeAssistant,
    discovery_data: DiscoveryInfoType,
    remove_discovery_updated: Callable[[], None] | None = None,
) -> None:
    """Stop discovery updates of being sent."""
    if remove_discovery_updated:
        remove_discovery_updated()
        remove_discovery_updated = None
    discovery_hash = get_discovery_hash(discovery_data)
    clear_discovery_hash(hass, discovery_hash)


async def async_remove_discovery_payload(
    hass: HomeAssistant, discovery_data: DiscoveryInfoType
) -> None:
    """Clear retained discovery payload.

    Remove discovery topic in broker to avoid rediscovery
    after a restart of Home Assistant.
    """
    discovery_topic = discovery_data[ATTR_DISCOVERY_TOPIC]
    await async_publish(hass, discovery_topic, None, retain=True)


async def async_remove_entity_discovery_payload(
    hass: HomeAssistant,
    entity_id: str,
    discovery_data: DiscoveryInfoType,
    registry_entry: er.RegistryEntry | None,
    main_device_id: str | None,
) -> None:
    """Clear the retained discovery payload of an entity removed from the registry.

    A device discovery topic is kept, as clearing it removes all components of the
    device, including the components of its child devices. It is cleared when the
    user removes the device, or when the device has no components left. The device
    of the payload is the device the entity was last registered with, the main
    device, which is the parent of a child device.
    """
    discovery_payload: MQTTDiscoveryPayload = discovery_data[ATTR_DISCOVERY_PAYLOAD]
    if (
        discovery_payload.device_discovery
        and registry_entry is not None
        and registry_entry.config_entry_id is not None
        and main_device_id is not None
    ):
        device_registry = dr.async_get(hass)
        if (
            registry_entry.device_id is None
            or device_registry.async_get(registry_entry.device_id) is None
        ):
            # Removed with its device, which is still being removed from the device
            # registry. The topic is cleared when the user removes the device.
            return
        application: str = discovery_payload[CONF_ORIGIN][CONF_NAME]
        _LOGGER.warning(
            "Although entity %s was removed from Home Assistant, it will be added "
            "again when a new MQTT discovery config is received from %s on topic "
            "%s. To prevent this, disable the entity instead, or configure %s to "
            "no longer send this entity",
            entity_id,
            application,
            discovery_data[ATTR_DISCOVERY_TOPIC],
            application,
        )
        # Remove the device if no components are left, as an empty device
        # discovery payload can no longer clean it up
        await async_cleanup_device_registry(
            hass, registry_entry.device_id, registry_entry.config_entry_id
        )
        await async_cleanup_device_registry(
            hass, main_device_id, registry_entry.config_entry_id
        )
        if device_registry.async_get(main_device_id) is None:
            await async_remove_discovery_payload(hass, discovery_data)
        return
    await async_remove_discovery_payload(hass, discovery_data)
    if (
        registry_entry is not None
        and main_device_id is not None
        and main_device_id != registry_entry.device_id
    ):
        # The removed child device can no longer clean up its parent device
        await async_cleanup_device_registry(
            hass, main_device_id, registry_entry.config_entry_id
        )


async def async_clear_discovery_topic_if_entity_removed(
    hass: HomeAssistant,
    discovery_data: DiscoveryInfoType,
    registry_entry: er.RegistryEntry,
    main_device_id: str | None,
    event: Event[er.EventEntityRegistryUpdatedData],
) -> None:
    """Clear the discovery topic if the entity is removed."""
    if event.data["action"] == "remove":
        mqtt_data = hass.data[DATA_MQTT]
        # Another entity can take over the entity ID of the removed entity
        if (
            remove_registry_hook := mqtt_data.discovery_registry_hooks.pop(
                discovery_data[ATTR_DISCOVERY_HASH], None
            )
        ) is not None:
            remove_registry_hook()
        disabled_entities = mqtt_data.discovery_discovered_and_disabled
        if (
            discovery_hash := disabled_entities.get_discovery_hash(
                (registry_entry.domain, DOMAIN, registry_entry.unique_id)
            )
        ) is not None:
            del disabled_entities[discovery_hash]
        # publish empty payload to config topic to avoid re-adding
        await async_remove_entity_discovery_payload(
            hass,
            event.data["entity_id"],
            discovery_data,
            registry_entry,
            main_device_id,
        )


class MqttDiscoveryDeviceUpdateMixin(ABC):
    """Add support for auto discovery for platforms without an entity."""

    def __init__(
        self,
        hass: HomeAssistant,
        discovery_data: DiscoveryInfoType,
        device_id: str | None,
        config_entry: ConfigEntry,
        log_name: str,
    ) -> None:
        """Initialize the update service."""

        self.hass = hass
        self.log_name = log_name

        self._discovery_data = discovery_data
        self._device_id = device_id
        self._config_entry = config_entry
        self._config_entry_id = config_entry.entry_id
        self._skip_device_removal: bool = False
        self._migrate_discovery: str | None = None

        discovery_hash = get_discovery_hash(discovery_data)
        self._remove_discovery_updated = async_dispatcher_connect(
            hass,
            MQTT_DISCOVERY_UPDATED.format(*discovery_hash),
            self.async_discovery_update,
        )
        # Tear down before the client disconnects, so subscriptions are not restored
        hass.data[DATA_MQTT].reload_dispatchers.append(self._entry_unload)
        self._remove_device_updated: Callable[[], None] | None = None
        if device_id is not None:
            self._remove_device_updated = async_track_device_registry_updated_event(
                hass, device_id, self._async_device_removed
            )
        _LOGGER.debug(
            "%s %s has been initialized",
            self.log_name,
            discovery_hash,
        )

    @callback
    def _entry_unload(self, *_: Any) -> None:
        """Handle cleanup when the config entry is unloaded."""
        stop_discovery_updates(
            self.hass, self._discovery_data, self._remove_discovery_updated
        )
        # A stale listener would clear the retained discovery payload
        # if the device is removed before the item is discovered again
        self._stop_device_updates()
        self._config_entry.async_create_task(self.hass, self.async_tear_down())

    @callback
    def _stop_device_updates(self) -> None:
        """Stop listening for device registry updates."""
        if self._remove_device_updated is not None:
            self._remove_device_updated()
            self._remove_device_updated = None

    async def async_discovery_update(
        self,
        discovery_payload: MQTTDiscoveryPayload,
    ) -> None:
        """Handle discovery update."""
        discovery_hash = get_discovery_hash(self._discovery_data)
        # Start discovery migration or rollback if migrate_discovery flag is set
        # and the discovery topic is valid and not yet migrating
        if (
            discovery_payload.migrate_discovery
            and self._migrate_discovery is None
            and self._discovery_data[ATTR_DISCOVERY_TOPIC]
            == discovery_payload.discovery_data[ATTR_DISCOVERY_TOPIC]
        ):
            self._migrate_discovery = self._discovery_data[ATTR_DISCOVERY_TOPIC]
            discovery_hash = self._discovery_data[ATTR_DISCOVERY_HASH]
            origin_info = get_origin_log_string(
                self._discovery_data[ATTR_DISCOVERY_PAYLOAD], include_url=False
            )
            action = "Rollback" if discovery_payload.device_discovery else "Migration"
            schema_type = "platform" if discovery_payload.device_discovery else "device"
            _LOGGER.info(
                "%s to MQTT %s discovery schema started for %s '%s'"
                "%s on topic %s. To complete %s, publish a %s discovery "
                "message with %s '%s'. After completed %s, "
                "publish an empty (retained) payload to %s",
                action,
                schema_type,
                discovery_hash[0],
                discovery_hash[1],
                origin_info,
                self._migrate_discovery,
                action.lower(),
                schema_type,
                discovery_hash[0],
                discovery_hash[1],
                action.lower(),
                self._migrate_discovery,
            )

            # Cleanup platform resources
            await self.async_tear_down()
            # Unregister and clean discovery
            stop_discovery_updates(
                self.hass, self._discovery_data, self._remove_discovery_updated
            )
            send_discovery_done(self.hass, self._discovery_data)
            return

        _LOGGER.debug(
            "Got update for %s with hash: %s '%s'",
            self.log_name,
            discovery_hash,
            discovery_payload,
        )
        new_discovery_topic = discovery_payload.discovery_data[ATTR_DISCOVERY_TOPIC]

        # Abort early if an update is not received via the registered discovery topic.
        # This can happen if a device and single component discovery payload
        # share the same discovery ID.
        if self._discovery_data[ATTR_DISCOVERY_TOPIC] != new_discovery_topic:
            # Prevent illegal updates
            old_origin_info = get_origin_log_string(
                self._discovery_data[ATTR_DISCOVERY_PAYLOAD], include_url=False
            )
            new_origin_info = get_origin_log_string(
                discovery_payload.discovery_data[ATTR_DISCOVERY_PAYLOAD],
                include_url=False,
            )
            new_origin_support_url = get_origin_support_url(
                discovery_payload.discovery_data[ATTR_DISCOVERY_PAYLOAD]
            )
            if new_origin_support_url:
                get_support = f"for support visit {new_origin_support_url}"
            else:
                get_support = (
                    "for documentation on migration to device schema or rollback to "
                    "discovery schema, visit https://www.home-assistant.io/integrations/"
                    "mqtt/#migration-from-single-component-to-device-based-discovery"
                )
            _LOGGER.warning(
                "Received a conflicting MQTT discovery message for %s '%s' which was "
                "previously discovered on topic %s%s; the conflicting discovery "
                "message was received on topic %s%s; %s",
                discovery_hash[0],
                discovery_hash[1],
                self._discovery_data[ATTR_DISCOVERY_TOPIC],
                old_origin_info,
                new_discovery_topic,
                new_origin_info,
                get_support,
            )
            send_discovery_done(self.hass, self._discovery_data)
            return

        if (
            discovery_payload
            and discovery_payload != self._discovery_data[ATTR_DISCOVERY_PAYLOAD]
        ):
            _LOGGER.debug(
                "Updating %s with hash %s",
                self.log_name,
                discovery_hash,
            )
            try:
                await self.async_update(discovery_payload)
            except probatio.Invalid as err:
                # Keep the current payload, so the update is validated again
                # when it is received again
                async_handle_schema_error(discovery_payload, err)
                return
            except dr.DeviceInfoError as err:
                # Cancel the update, the current config remains active
                _log_device_info_error(err)
                return
            finally:
                send_discovery_done(self.hass, self._discovery_data)
            self._discovery_data[ATTR_DISCOVERY_PAYLOAD] = discovery_payload
        elif not discovery_payload:
            # Unregister and clean up the current discovery instance
            stop_discovery_updates(
                self.hass, self._discovery_data, self._remove_discovery_updated
            )
            await self._async_tear_down(discovery_payload.kept_devices)
            send_discovery_done(self.hass, self._discovery_data)
            _LOGGER.debug(
                "%s %s has been removed",
                self.log_name,
                discovery_hash,
            )
        else:
            # Normal update without change
            send_discovery_done(self.hass, self._discovery_data)
            _LOGGER.debug(
                "%s %s no changes",
                self.log_name,
                discovery_hash,
            )
            return

    async def _async_device_removed(
        self, event: Event[EventDeviceRegistryUpdatedData]
    ) -> None:
        """Handle the manual removal of a device."""
        if self._skip_device_removal or not async_removed_from_device(event):
            return
        # Prevent a second cleanup round after the device is removed
        self._stop_device_updates()
        self._skip_device_removal = True
        # Unregister and clean up and publish an empty payload
        # so the service is not rediscovered after a restart
        stop_discovery_updates(
            self.hass, self._discovery_data, self._remove_discovery_updated
        )
        await self._async_tear_down()
        # The device removal hook clears a device discovery topic
        if not self._discovery_data[ATTR_DISCOVERY_PAYLOAD].device_discovery:
            await async_remove_discovery_payload(self.hass, self._discovery_data)

    async def _async_tear_down(self, kept_devices: KeptDevices | None = None) -> None:
        """Handle the cleanup of the discovery service."""
        # Cleanup platform resources
        await self.async_tear_down()
        # remove the service for auto discovery updates and clean up the device registry
        if not self._skip_device_removal:
            # Prevent a second cleanup round after the device is removed
            self._skip_device_removal = True
            await async_cleanup_removed_component_device(
                self.hass, self._device_id, self._config_entry_id, kept_devices
            )

    @abstractmethod
    async def async_update(self, discovery_data: MQTTDiscoveryPayload) -> None:
        """Handle the update of platform specific parts, extend to the platform."""

    @abstractmethod
    async def async_tear_down(self) -> None:
        """Handle the cleanup of platform specific parts, extend to the platform."""


class MqttDiscoveryUpdateMixin(Entity):
    """Mixin used to handle updated discovery message for entity based platforms."""

    # The registered device or parent device, set by MqttEntityDeviceInfo
    _main_device_id: str | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        discovery_data: DiscoveryInfoType | None,
        discovery_update: Callable[[MQTTDiscoveryPayload], Coroutine[Any, Any, None]]
        | None = None,
    ) -> None:
        """Initialize the discovery update mixin."""
        self._discovery_data = discovery_data
        self._discovery_update = discovery_update
        self._remove_discovery_updated: Callable[[], None] | None = None
        self._removed_from_hass = False
        self._added_to_hass = False
        if discovery_data is None:
            return
        mqtt_data = hass.data[DATA_MQTT]
        self._registry_hooks = mqtt_data.discovery_registry_hooks
        discovery_hash: tuple[str, str] = discovery_data[ATTR_DISCOVERY_HASH]
        self._migrate_discovery: str | None = None
        if discovery_hash in self._registry_hooks:
            self._registry_hooks.pop(discovery_hash)()

    @override
    async def async_prepare_to_add_to_hass(self) -> None:
        """Register discovery cleanup that must also run if the add is aborted."""
        self._added_to_hass = False
        # Before the device registration below, which aborts the add when it fails
        if self._discovery_data is not None:
            self.async_on_remove(self._async_teardown_discovery_on_remove)
        await super().async_prepare_to_add_to_hass()

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to discovery updates."""
        await super().async_added_to_hass()
        self._removed_from_hass = False
        if not self._discovery_data:
            return
        discovery_hash: tuple[str, str] = self._discovery_data[ATTR_DISCOVERY_HASH]
        debug_info.add_entity_discovery_data(
            self.hass, self._discovery_data, self.entity_id
        )
        # Set in case the entity has been removed and is re-added
        set_discovery_hash(self.hass, self._discovery_data)
        # The entity is loaded, so it is no longer tracked as disabled
        self.hass.data[DATA_MQTT].discovery_discovered_and_disabled.pop(
            discovery_hash, None
        )
        self._remove_discovery_updated = async_dispatcher_connect(
            self.hass,
            MQTT_DISCOVERY_UPDATED.format(*discovery_hash),
            self._async_discovery_callback,
        )

    async def _async_remove_state_and_registry_entry(
        self: MqttDiscoveryUpdateMixin, kept_devices: KeptDevices | None
    ) -> None:
        """Remove entity's state and entity registry entry.

        Remove entity from entity registry if it is registered,
        this also removes the state. If the entity is not in the entity
        registry, just remove the state.
        """
        entity_registry = er.async_get(self.hass)
        if entity_entry := entity_registry.async_get(self.entity_id):
            entity_registry.async_remove(self.entity_id)
            await async_cleanup_removed_component_device(
                self.hass,
                entity_entry.device_id,
                entity_entry.config_entry_id,
                kept_devices,
            )
        else:
            await self.async_remove(force_remove=True)

    async def _async_process_discovery_update(
        self,
        payload: MQTTDiscoveryPayload,
        discovery_update: Callable[[MQTTDiscoveryPayload], Coroutine[Any, Any, None]],
        discovery_data: DiscoveryInfoType,
    ) -> None:
        """Process discovery update."""
        try:
            await discovery_update(payload)
        finally:
            send_discovery_done(self.hass, discovery_data)

    async def _async_process_discovery_update_and_remove(
        self, payload: MQTTDiscoveryPayload
    ) -> None:
        """Process discovery update and remove entity."""
        if TYPE_CHECKING:
            assert self._discovery_data
        self._cleanup_discovery_on_remove()
        if self._migrate_discovery is None:
            # Unload and cleanup registry
            await self._async_remove_state_and_registry_entry(payload.kept_devices)
        else:
            # Only unload the entity
            await self.async_remove(force_remove=True)
        send_discovery_done(self.hass, self._discovery_data)

    @callback
    def _async_discovery_callback(self, payload: MQTTDiscoveryPayload) -> None:
        """Handle discovery update.

        If the payload has changed we will create a task to
        do the discovery update.

        As this callback can fire when nothing has changed, this
        is a normal function to avoid task creation until it is needed.
        """
        if TYPE_CHECKING:
            assert self._discovery_data
        discovery_hash = get_discovery_hash(self._discovery_data)
        # Start discovery migration or rollback if migrate_discovery flag is set
        # and the discovery topic is valid and not yet migrating
        if (
            payload.migrate_discovery
            and self._migrate_discovery is None
            and self._discovery_data[ATTR_DISCOVERY_TOPIC]
            == payload.discovery_data[ATTR_DISCOVERY_TOPIC]
        ):
            if self.unique_id is None or self.device_info is None:
                _LOGGER.error(
                    "Discovery migration is not possible for "
                    "for entity %s on topic %s. A unique_id "
                    "and device context is required, got unique_id: %s, device: %s",
                    self.entity_id,
                    self._discovery_data[ATTR_DISCOVERY_TOPIC],
                    self.unique_id,
                    self.device_info,
                )
                send_discovery_done(self.hass, self._discovery_data)
                return

            self._migrate_discovery = self._discovery_data[ATTR_DISCOVERY_TOPIC]
            discovery_hash = self._discovery_data[ATTR_DISCOVERY_HASH]
            origin_info = get_origin_log_string(
                self._discovery_data[ATTR_DISCOVERY_PAYLOAD], include_url=False
            )
            action = "Rollback" if payload.device_discovery else "Migration"
            schema_type = "platform" if payload.device_discovery else "device"
            _LOGGER.info(
                "%s to MQTT %s discovery schema started for entity %s"
                "%s on topic %s. To complete %s, publish a %s discovery "
                "message with %s entity '%s'. After completed %s, "
                "publish an empty (retained) payload to %s",
                action,
                schema_type,
                self.entity_id,
                origin_info,
                self._migrate_discovery,
                action.lower(),
                schema_type,
                discovery_hash[0],
                discovery_hash[1],
                action.lower(),
                self._migrate_discovery,
            )
        old_payload = self._discovery_data[ATTR_DISCOVERY_PAYLOAD]
        _LOGGER.debug(
            "Got update for entity with hash: %s '%s'",
            discovery_hash,
            payload,
        )
        new_discovery_topic = payload.discovery_data[ATTR_DISCOVERY_TOPIC]
        # Abort early if an update is not received via the registered discovery topic.
        # This can happen if a device and single component discovery payload
        # share the same discovery ID.
        if self._discovery_data[ATTR_DISCOVERY_TOPIC] != new_discovery_topic:
            # Prevent illegal updates
            old_origin_info = get_origin_log_string(
                self._discovery_data[ATTR_DISCOVERY_PAYLOAD], include_url=False
            )
            new_origin_info = get_origin_log_string(
                payload.discovery_data[ATTR_DISCOVERY_PAYLOAD], include_url=False
            )
            new_origin_support_url = get_origin_support_url(
                payload.discovery_data[ATTR_DISCOVERY_PAYLOAD]
            )
            if new_origin_support_url:
                get_support = f"for support visit {new_origin_support_url}"
            else:
                get_support = (
                    "for documentation on migration to device schema or rollback to "
                    "discovery schema, visit https://www.home-assistant.io/integrations/"
                    "mqtt/#migration-from-single-component-to-device-based-discovery"
                )
            _LOGGER.warning(
                "Received a conflicting MQTT discovery message for entity %s; the "
                "entity was previously discovered on topic %s%s; the conflicting "
                "discovery message was received on topic %s%s; %s",
                self.entity_id,
                self._discovery_data[ATTR_DISCOVERY_TOPIC],
                old_origin_info,
                new_discovery_topic,
                new_origin_info,
                get_support,
            )
            send_discovery_done(self.hass, self._discovery_data)
            return

        if not payload:
            # Empty payload: Remove component
            if self._migrate_discovery is None:
                _LOGGER.info("Removing component: %s", self.entity_id)
            else:
                _LOGGER.info("Unloading component: %s", self.entity_id)
            self.hass.async_create_task(
                self._async_process_discovery_update_and_remove(payload)
            )
        elif self._discovery_update:
            if old_payload != payload:
                # Non-empty, changed payload: Notify component
                _LOGGER.info("Updating component: %s", self.entity_id)
                self.hass.async_create_task(
                    self._async_process_discovery_update(
                        payload, self._discovery_update, self._discovery_data
                    )
                )
            else:
                # Non-empty, unchanged payload: Ignore to avoid changing states
                _LOGGER.debug("Ignoring unchanged update for: %s", self.entity_id)
                # The current config is sent again, so a rejected update is reverted
                self._discovery_data.pop(ATTR_DISCOVERY_UPDATE_REJECTED, None)
                send_discovery_done(self.hass, self._discovery_data)

    @override
    async def async_removed_from_registry(self) -> None:
        """Clear retained discovery topic in broker."""
        if not self._removed_from_hass and self._discovery_data is not None:
            # Stop subscribing to discovery updates to not trigger when we
            # clear the discovery topic
            self._cleanup_discovery_on_remove()

            # Clear the discovery topic so the entity is not
            # rediscovered after a restart
            await async_remove_entity_discovery_payload(
                self.hass,
                self.entity_id,
                self._discovery_data,
                self.registry_entry,
                self._main_device_id,
            )

    @callback
    def _async_teardown_discovery_on_remove(self) -> None:
        """Tear down discovery when the entity is removed or its add is aborted.

        Registered via async_on_remove in async_prepare_to_add_to_hass so it also
        runs on the abort path, where async_will_remove_from_hass is never called.
        When the add is aborted while the entity is already registered (e.g. a
        disabled entity), or when the entity is removed because it was disabled,
        a registry hook is installed so the retained discovery topic is cleared
        if the entity is later removed from the registry.
        """
        if TYPE_CHECKING:
            assert self._discovery_data is not None
        if self.registry_entry is not None and (
            not self._added_to_hass or self.registry_entry.disabled
        ):
            discovery_hash: tuple[str, str] = self._discovery_data[ATTR_DISCOVERY_HASH]
            if self.registry_entry.disabled:
                # Allow the disabled entity to be removed via MQTT discovery
                self.hass.data[DATA_MQTT].discovery_discovered_and_disabled[
                    discovery_hash
                ] = DiscoveredDisabledEntity(
                    (
                        self.registry_entry.domain,
                        DOMAIN,
                        self.registry_entry.unique_id,
                    ),
                    self._discovery_data,
                )
            self._registry_hooks[discovery_hash] = (
                async_track_entity_registry_updated_event(
                    self.hass,
                    self.entity_id,
                    partial(
                        async_clear_discovery_topic_if_entity_removed,
                        self.hass,
                        self._discovery_data,
                        self.registry_entry,
                        self._main_device_id,
                    ),
                )
            )
        self._cleanup_discovery_on_remove()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Stop listening to signal and cleanup discovery data."""
        self._cleanup_discovery_on_remove()
        await super().async_will_remove_from_hass()

    def _cleanup_discovery_on_remove(self) -> None:
        """Stop listening to signal and cleanup discovery data."""
        if self._discovery_data and not self._removed_from_hass:
            stop_discovery_updates(
                self.hass, self._discovery_data, self._remove_discovery_updated
            )
            self._removed_from_hass = True


def device_info_from_specifications(
    specifications: dict[str, Any] | None,
) -> DeviceInfo | None:
    """Return a device description for device registry."""
    if not specifications:
        return None

    info = DeviceInfo(
        identifiers={(DOMAIN, id_) for id_ in specifications[CONF_IDENTIFIERS]},
        connections={
            (conn_[0], conn_[1]) for conn_ in specifications[CONF_CONNECTIONS]
        },
    )

    if CONF_MANUFACTURER in specifications:
        info.manufacturer = specifications[CONF_MANUFACTURER]

    if CONF_MODEL in specifications:
        info.model = specifications[CONF_MODEL]

    if CONF_MODEL_ID in specifications:
        info.model_id = specifications[CONF_MODEL_ID]

    if CONF_NAME in specifications:
        info.name = specifications[CONF_NAME]

    if CONF_HW_VERSION in specifications:
        info.hw_version = specifications[CONF_HW_VERSION]

    if CONF_SERIAL_NUMBER in specifications:
        info.serial_number = specifications[CONF_SERIAL_NUMBER]

    if CONF_SW_VERSION in specifications:
        info.sw_version = specifications[CONF_SW_VERSION]

    if CONF_SUGGESTED_AREA in specifications:
        info.suggested_area = specifications[CONF_SUGGESTED_AREA]

    if CONF_CONFIGURATION_URL in specifications:
        info.configuration_url = specifications[CONF_CONFIGURATION_URL]

    return info


def _via_device_identifier(
    specifications: dict[str, Any] | None,
) -> tuple[str, str] | None:
    """Return the device registry identifier of the referenced via device."""
    if not specifications or CONF_VIA_DEVICE not in specifications:
        return None
    return (DOMAIN, specifications[CONF_VIA_DEVICE])


@callback
def ensure_via_device_exists(
    hass: HomeAssistant,
    specifications: dict[str, Any] | None,
    config_entry: ConfigEntry,
) -> None:
    """Ensure the via device is in the device registry.

    MQTT discovery can announce a child device before its via device, so the
    referenced parent is stub-created here when it does not yet exist.
    """
    if (identifier := _via_device_identifier(specifications)) is None:
        return

    device_registry = dr.async_get(hass)
    if device_registry.async_get_device_by_identifier(
        identifier, config_entry.entry_id
    ):
        return

    _LOGGER.debug(
        "Device identifier %s referenced as via_device not found in the "
        "Device Registry, creating new entry",
        identifier,
    )
    try:
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={identifier},
        )
    except dr.DeviceInfoError as err:
        _log_device_info_error(err)


@callback
def _resolve_via_device_id(
    hass: HomeAssistant,
    specifications: dict[str, Any] | None,
    config_entry: ConfigEntry,
    device_info: DeviceInfo,
) -> str | None:
    """Resolve the referenced via device to its device registry id.

    Best-effort read-only lookup: returns None when no via device is referenced,
    the referenced device is not (yet) registered or it is the device itself. It
    never raises, so a missing parent cannot abort entity setup given MQTT's
    non-deterministic discovery order.
    """
    if (identifier := _via_device_identifier(specifications)) is None:
        return None
    if TYPE_CHECKING:
        assert specifications is not None
    device_registry = dr.async_get(hass)
    via_device = device_registry.async_get_device_by_identifier(
        identifier, config_entry.entry_id
    )
    if via_device is None:
        return None
    # The via device can resolve to the device itself, through an identifier the
    # device registry retained from an earlier registration or through a matching
    # connection. A device can not be its own via device, so the reference is ignored.
    identifiers = device_info.identifiers
    connections = device_info.connections
    if any(
        device.id == via_device.id
        for device in device_registry.async_get_devices(
            identifiers=None if identifiers is Undefined else identifiers,
            connections=None if connections is Undefined else connections,
            config_entry_id=config_entry.entry_id,
        )
    ):
        _LOGGER.warning(
            "The device with identifiers %s and connections %s has via_device '%s' "
            "that references the device itself, the via_device is ignored. A device "
            "can not be its own via device, update the device configuration to remove "
            "or correct via_device",
            specifications[CONF_IDENTIFIERS],
            specifications[CONF_CONNECTIONS],
            identifier[1],
        )
        return None
    return via_device.id


class MqttEntityDeviceInfo(Entity):
    """Mixin used for mqtt platforms that support the device registry."""

    _parent_device_id: str | None = None
    _registered_device_id: str | None = None
    # Kept after a failed registration, as the entity stays linked to its device
    _main_device_id: str | None = None
    # The device of the registry entry before the entity is added, set by MqttEntity
    _previous_device_id: str | None = None
    _register_device_on_add = False

    def __init__(self, config: ConfigType, config_entry: ConfigEntry) -> None:
        """Initialize the device mixin."""
        self._device_specifications = self._device_specifications_from_config(config)
        self._config_entry = config_entry

    @callback
    def async_register_device_on_add(self) -> None:
        """Register the device when the entity is added.

        Used for discovered and YAML entities, which can have a child device. The
        entity platform registers the device of a subentry entity, with its
        subentry ID.
        """
        self._register_device_on_add = True

    @override
    async def async_prepare_to_add_to_hass(self) -> None:
        """Register the device, right before the entity platform links it.

        The YAML entities are added one by one. When a rejected entity, like one
        with a duplicate unique ID, cleans up its devices, a device shared with a
        later entity must not have been registered for that later entity yet.
        """
        await super().async_prepare_to_add_to_hass()
        if self._register_device_on_add:
            self.async_register_device(self._device_specifications)

    def _device_specifications_from_config(
        self, config: ConfigType
    ) -> dict[str, Any] | None:
        """Return the device specifications, a device requires a unique ID."""
        return config.get(CONF_DEVICE) if self.unique_id is not None else None

    @callback
    def async_register_device(
        self, device_specifications: dict[str, Any] | None
    ) -> dr.AnyDeviceEntry | None:
        """Register the device, a parent device is registered before its child device.

        The device specifications are only used for the entity when the device is
        registered. Raises DeviceInfoError when it can not be registered.
        """
        if (device_info := self._main_device_info(device_specifications)) is None:
            self._device_specifications = device_specifications
            self._parent_device_id = self._registered_device_id = None
            return None
        if TYPE_CHECKING:
            assert device_specifications is not None
        device_registry = dr.async_get(self.hass)
        config_entry_id = self._config_entry.entry_id
        device = device_registry.async_get_or_create_from_info(
            config_entry_id=config_entry_id, device_info=device_info
        )
        if CONF_CHILD_DEVICE not in device_specifications:
            self._device_specifications = device_specifications
            self._parent_device_id = None
            self._registered_device_id = self._main_device_id = device.id
            return device
        try:
            child_device = device_registry.async_get_or_create_child_from_info(
                config_entry_id=config_entry_id,
                device_info=self._child_device_info(device_specifications, device.id),
            )
        except dr.DeviceInfoError:
            # The parent device may have been registered for this child device only
            self._config_entry.async_create_task(
                self.hass,
                async_cleanup_device_registry(
                    self.hass,
                    device.id,
                    config_entry_id,
                ),
                "mqtt cleanup parent device",
            )
            raise
        self._device_specifications = device_specifications
        self._parent_device_id = self._main_device_id = device.id
        self._registered_device_id = child_device.id
        return child_device

    @callback
    @override
    def add_to_platform_abort(self) -> None:
        """Abort adding the entity and clean up a device it no longer uses.

        Without a registry entry, this is the device registered for the entity.
        A disabled entity is linked to its new device before the add is aborted,
        leaving its previous device unused.
        """
        hass = self.hass
        super().add_to_platform_abort()
        if self.registry_entry is None:
            unused_device_id = self._registered_device_id
        elif self._previous_device_id != self.registry_entry.device_id:
            unused_device_id = self._previous_device_id
        else:
            return
        if unused_device_id is None:
            return
        self._config_entry.async_create_task(
            hass,
            async_cleanup_device_registry(
                hass,
                unused_device_id,
                self._config_entry.entry_id,
            ),
            "mqtt cleanup device of aborted entity",
        )

    def _main_device_info(
        self, device_specifications: dict[str, Any] | None
    ) -> DeviceInfo | None:
        """Return the device info from the device specifications."""
        info = device_info_from_specifications(device_specifications)
        if info is not None and (
            via_device_id := _resolve_via_device_id(
                self.hass, device_specifications, self._config_entry, info
            )
        ):
            info.via_device_id = via_device_id
        return info

    def _child_device_info(
        self, device_specifications: dict[str, Any], parent_device_id: str
    ) -> ChildDeviceInfo:
        """Return the child device info from the device specifications."""
        child_device = device_specifications[CONF_CHILD_DEVICE]
        info = ChildDeviceInfo(
            identifiers={(DOMAIN, id_) for id_ in child_device[CONF_IDENTIFIERS]},
            parent_device_id=parent_device_id,
        )
        if CONF_NAME in child_device:
            info.name = child_device[CONF_NAME]
        return info

    async def device_info_discovery_update(self, config: DiscoveryInfoType) -> None:
        """Handle updated discovery message.

        Raises DeviceInfoError when the device can not be registered.
        """
        device_specifications = self._device_specifications_from_config(config)
        ensure_via_device_exists(self.hass, device_specifications, self._config_entry)
        device = self.async_register_device(device_specifications)
        device_id = device.id if device is not None else None
        # The entity platform only links the device when the entity is added
        if (
            self.registry_entry is None
            or (old_device_id := self.registry_entry.device_id) == device_id
        ):
            return
        er.async_get(self.hass).async_update_entity(self.entity_id, device_id=device_id)
        await async_cleanup_device_registry(
            self.hass,
            old_device_id,
            self._config_entry.entry_id,
        )

    @property
    @override
    def device_info(self) -> DeviceInfo | ChildDeviceInfo | None:
        """Return a device description for device registry."""
        if self._parent_device_id is not None:
            if TYPE_CHECKING:
                assert self._device_specifications is not None
            return self._child_device_info(
                self._device_specifications, self._parent_device_id
            )
        return self._main_device_info(self._device_specifications)


class MqttEntity(
    MqttAttributesMixin,
    MqttAvailabilityMixin,
    MqttDiscoveryUpdateMixin,
    MqttEntityDeviceInfo,
):
    """Representation of an MQTT entity."""

    _attr_force_update = False
    _attr_has_entity_name = True
    _attr_should_poll = False
    _default_name: str | None
    _entity_id_format: str
    _update_registry_entity_id: str | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        config: ConfigType,
        config_entry: ConfigEntry,
        discovery_data: DiscoveryInfoType | None,
    ) -> None:
        """Init the MQTT Entity."""
        self.hass = hass
        self._config: ConfigType = config
        self._attr_unique_id = config.get(CONF_UNIQUE_ID)
        self._sub_state: dict[str, EntitySubscription] = {}
        self._discovery = discovery_data is not None
        self._subscriptions: dict[str, dict[str, Any]]

        # Load config
        self._setup_from_config(self._config)
        self._setup_common_attributes_from_config(self._config)

        # Initialize entity_id from config
        self._init_entity_registry(discovery_data)

        # Initialize mixin classes
        MqttAttributesMixin.__init__(self, config)
        MqttAvailabilityMixin.__init__(self, config)
        MqttDiscoveryUpdateMixin.__init__(
            self, hass, discovery_data, self.discovery_update
        )
        MqttEntityDeviceInfo.__init__(self, config, config_entry)
        ensure_via_device_exists(
            self.hass, self._device_specifications, self._config_entry
        )

    def _init_entity_registry(self, discovery_data: DiscoveryInfoType | None) -> None:
        """Set entity_id from default_entity_id if defined in config.

        Check if the previous registry state was disabled
        or is set to be disabled initially for discovered entities.
        """
        object_id: str
        default_entity_id: str | None
        if default_entity_id := self._config.get(CONF_DEFAULT_ENTITY_ID):
            domain, _, object_id = default_entity_id.partition(".")
            entity_domain = self._entity_id_format.split(".")[0]
            if object_id and domain != entity_domain:
                _LOGGER.warning(
                    "The default_entity_id %s of a %s entity has the %s domain; "
                    "using %s.%s as the default instead",
                    default_entity_id,
                    entity_domain,
                    domain,
                    entity_domain,
                    object_id,
                )
            self.entity_id = async_generate_entity_id(  # pylint: disable=home-assistant-entity-sets-entity-id
                self._entity_id_format, object_id, None, self.hass
            )

        if self.unique_id is None:
            return
        # Check for previous deleted entities
        entity_registry = er.async_get(self.hass)
        entity_platform = self._entity_id_format.split(".")[0]
        if registry_entity_id := entity_registry.async_get_entity_id(
            entity_platform, DOMAIN, self.unique_id
        ):
            self._previous_device_id = entity_registry.entities[
                registry_entity_id
            ].device_id
        if (
            deleted_entry := entity_registry.deleted_entities.get(
                (entity_platform, DOMAIN, self.unique_id)
            )
        ) and deleted_entry.entity_id != self.entity_id:
            # Plan to update the entity_id based on `default_entity_id`
            # if a deleted entity was found
            self._update_registry_entity_id = self.entity_id
        if (
            reenable_condition := (
                deleted_entry
                and self._config[CONF_ENABLED_BY_DEFAULT]
                and deleted_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            )
        ) or (
            deleted_entry
            and self._config[CONF_VISIBLE_BY_DEFAULT]
            and deleted_entry.hidden_by is not None
        ):
            # Enable previous deleted entity,
            # if it was not disabled by the user.
            # Only reset hidden by flag if it was not hidden by the user.
            if (
                deleted_entry.hidden_by is er.RegistryEntryHider.USER
                and self._config[CONF_VISIBLE_BY_DEFAULT]
            ):
                _LOGGER.info(
                    "Restored entity %s was configured as visible by default, "
                    "but was hidden by the user before, and will remain hidden",
                    self.entity_id,
                )
            if deleted_entry.hidden_by is er.RegistryEntryHider.USER:
                hidden_by: er.RegistryEntryHider | None = er.RegistryEntryHider.USER
            else:
                hidden_by = (
                    None
                    if self._config[CONF_VISIBLE_BY_DEFAULT]
                    else er.RegistryEntryHider.INTEGRATION
                )
            recreated_entry = entity_registry.async_get_or_create(
                entity_platform, DOMAIN, self.unique_id
            )
            entity_registry.async_update_entity(
                recreated_entry.entity_id,
                disabled_by=None if reenable_condition else Undefined,
                hidden_by=hidden_by,
            )

        if discovery_data is None:
            return

        # Allow a disabled entity and device registry
        # to be cleaned up via MQTT discovery
        existing_entry: er.RegistryEntry | None = None
        if existing_entity_id := entity_registry.async_get_entity_id(
            entity_platform, DOMAIN, self.unique_id
        ):
            existing_entry = entity_registry.async_get(existing_entity_id)

        # Store discovery hash for new entities that are initial disabled
        # or for entries that are disabled in the registry,
        # so they can be removed with an empty discovery payload
        if (
            existing_entity_id is None and not self._config[CONF_ENABLED_BY_DEFAULT]
        ) or (existing_entry and existing_entry.disabled_by is not None):
            mqtt_data = self.hass.data[DATA_MQTT]
            mqtt_data.discovery_discovered_and_disabled[
                discovery_data[ATTR_DISCOVERY_HASH]
            ] = DiscoveredDisabledEntity(
                (entity_platform, DOMAIN, self.unique_id), discovery_data
            )

    @final
    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to MQTT events."""
        if self._update_registry_entity_id is not None:
            entity_registry = er.async_get(self.hass)
            entity_registry.async_update_entity(
                self.entity_id, new_entity_id=self._update_registry_entity_id
            )
            self._update_registry_entity_id = None
        await self._async_cleanup_previous_device()

        await super().async_added_to_hass()
        await self._async_finish_update_config()
        self._subscriptions = {}
        self._prepare_subscribe_topics()
        self._sub_state = subscription.async_prepare_subscribe_topics(
            self.hass,
            self._sub_state,
            self._subscriptions,
        )
        await self._subscribe_topics()
        await self.mqtt_async_added_to_hass()
        self._added_to_hass = True

    async def _async_cleanup_previous_device(self) -> None:
        """Clean up the previous device when the entity was added to another device.

        The entity platform links the registry entry to the new device when the
        entity is added, leaving the previous device unused.
        """
        if (previous_device_id := self._previous_device_id) is None:
            return
        self._previous_device_id = None
        if TYPE_CHECKING:
            assert self.registry_entry is not None
        if previous_device_id == self.registry_entry.device_id:
            return
        await async_cleanup_device_registry(
            self.hass,
            previous_device_id,
            self._config_entry.entry_id,
        )

    async def mqtt_async_added_to_hass(self) -> None:
        """Call before the discovery message is acknowledged.

        To be extended by subclasses.
        """

    async def _async_finish_update_config(self) -> None:
        """Called after added to hass and after discovery update.

        To be extended by subclasses.
        """

    async def discovery_update(self, discovery_payload: MQTTDiscoveryPayload) -> None:
        """Handle updated discovery message."""
        try:
            config: DiscoveryInfoType = validate_child_device_has_unique_id(
                self.config_schema()(discovery_payload)
            )
        except probatio.Invalid as err:
            async_handle_schema_error(discovery_payload, err)
            return
        if TYPE_CHECKING:
            assert self._discovery_data is not None
        try:
            await self.device_info_discovery_update(config)
        except dr.DeviceInfoError as err:
            # Cancel the update, the entity keeps its current config and device
            _log_device_info_error(err)
            # Removing the device must not clear the topic with the rejected config
            self._discovery_data[ATTR_DISCOVERY_UPDATE_REJECTED] = True
            return
        self._discovery_data[ATTR_DISCOVERY_PAYLOAD] = discovery_payload
        self._discovery_data.pop(ATTR_DISCOVERY_UPDATE_REJECTED, None)
        self._config = config
        self._setup_from_config(self._config)
        self._setup_common_attributes_from_config(self._config)
        await self._async_finish_update_config()

        # Prepare MQTT subscriptions
        self.attributes_prepare_discovery_update(config)
        self.availability_prepare_discovery_update(config)
        self._subscriptions = {}
        self._prepare_subscribe_topics()
        # Also when empty, to unsubscribe topics removed by the update
        self._sub_state = subscription.async_prepare_subscribe_topics(
            self.hass,
            self._sub_state,
            self._subscriptions,
        )

        # Finalize MQTT subscriptions
        await self.attributes_discovery_update(config)
        await self.availability_discovery_update(config)
        await self._subscribe_topics()
        self.async_write_ha_state()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe when removed."""
        self._sub_state = subscription.async_unsubscribe_topics(
            self.hass, self._sub_state
        )
        await super().async_will_remove_from_hass()
        debug_info.remove_entity_data(self.hass, self.entity_id)

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Move debug info and subscriptions to the new entity_id."""
        super().async_entity_id_changed(old_entity_id)
        debug_info.rename_entity_data(self.hass, old_entity_id, self.entity_id)
        for sub_state in (
            self._sub_state,
            self._attributes_sub_state,
            self._availability_sub_state,
        ):
            for sub in sub_state.values():
                sub.entity_id = self.entity_id

    async def async_publish_with_config(
        self, topic: str, payload: PublishPayloadType
    ) -> None:
        """Publish payload to a topic using config."""
        kwargs: dict[str, Any] = {
            key: value for key, value in self._config.items() if key in PUBLISH_KWARGS
        }
        qos: int = self._config[CONF_QOS]
        retain: bool = self._config[CONF_RETAIN]
        encoding: str = self._config[CONF_ENCODING]
        log_message(
            self.hass, self.entity_id, topic, payload, qos, retain, encoding, **kwargs
        )
        await async_publish(self.hass, topic, payload, qos, retain, encoding, **kwargs)

    @staticmethod
    @abstractmethod
    def config_schema() -> VolSchemaType:
        """Return the config schema."""

    def _set_entity_name(self, config: ConfigType) -> None:
        """Help setting the entity name if needed."""
        entity_name: str | Undefined | None = config.get(CONF_NAME, Undefined)
        # Only set _attr_name if it is needed
        if entity_name is not Undefined:
            self._attr_name = entity_name
        elif not self._default_to_device_class_name():
            # Assign the default name
            self._attr_name = self._default_name
        elif hasattr(self, "_attr_name"):
            # An entity name was not set in the config
            # don't set the name attribute and derive
            # the name from the device_class
            delattr(self, "_attr_name")
        if CONF_DEVICE in config and CONF_NAME not in config[CONF_DEVICE]:
            _LOGGER.info(
                "MQTT device information always needs to include a name, got %s, "
                "if device information is shared between multiple entities, the device "
                "name must be included in each entity's device configuration",
                config,
            )

    def _setup_common_attributes_from_config(self, config: ConfigType) -> None:
        """(Re)Setup the common attributes for the entity."""
        self._attr_entity_category = config.get(CONF_ENTITY_CATEGORY)
        self._attr_entity_registry_enabled_default = bool(
            config.get(CONF_ENABLED_BY_DEFAULT, True)
        )
        self._attr_entity_registry_visible_default = bool(
            config.get(CONF_VISIBLE_BY_DEFAULT, True)
        )
        self._attr_icon = config.get(CONF_ICON)
        self._attr_entity_picture = config.get(CONF_ENTITY_PICTURE)
        # Set the entity name if needed
        self._set_entity_name(config)

    def _setup_from_config(self, config: ConfigType) -> None:
        """(Re)Setup the entity."""

    @abstractmethod
    @callback
    def _prepare_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""

    @abstractmethod
    async def _subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""

    @callback
    def _attrs_have_changed(
        self, attrs_snapshot: tuple[tuple[str, Any | Undefined], ...]
    ) -> bool:
        """Return True if attributes on entity changed or if update is forced."""
        if self._attr_force_update:
            return True
        for attribute, last_value in attrs_snapshot:
            if getattr(self, attribute, Undefined) != last_value:
                return True
        return False

    @callback
    @override
    def _message_callback(
        self,
        msg_callback: MessageCallbackType,
        attributes: set[str] | None,
        msg: ReceiveMessage,
    ) -> None:
        """Process the message callback."""
        if attributes is not None:
            attrs_snapshot: tuple[tuple[str, Any | Undefined], ...] = tuple(
                (attribute, getattr(self, attribute, Undefined))
                for attribute in attributes
            )
        mqtt_data = self.hass.data[DATA_MQTT]
        messages = mqtt_data.debug_info_entities[self.entity_id]["subscriptions"][
            msg.subscribed_topic
        ]["messages"]
        if msg not in messages:
            messages.append(msg)

        try:
            msg_callback(msg)
        except MqttValueTemplateException as exc:
            _LOGGER.warning(exc)
            return

        if attributes is not None and self._attrs_have_changed(attrs_snapshot):
            mqtt_data.state_write_requests.write_state_request(self)

    def add_subscription(
        self,
        state_topic_config_key: str,
        msg_callback: Callable[[ReceiveMessage], None],
        tracked_attributes: set[str] | None,
        disable_encoding: bool = False,
    ) -> bool:
        """Add a subscription."""
        qos: int = self._config[CONF_QOS]
        encoding: str | None = None
        if not disable_encoding:
            encoding = self._config[CONF_ENCODING] or None
        if (
            state_topic_config_key in self._config
            and self._config[state_topic_config_key] is not None
        ):
            self._subscriptions[state_topic_config_key] = {
                "topic": self._config[state_topic_config_key],
                "msg_callback": partial(
                    self._message_callback, msg_callback, tracked_attributes
                ),
                "entity_id": self.entity_id,
                "qos": qos,
                "encoding": encoding,
                "job_type": HassJobType.Callback,
            }
            return True
        return False


def update_device(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    config: ConfigType,
) -> str | None:
    """Update device registry.

    Raises DeviceInfoError when the device can not be registered.
    """
    if CONF_DEVICE not in config:
        return None

    device: DeviceEntry | None = None
    device_registry = dr.async_get(hass)
    config_entry_id = config_entry.entry_id
    specifications = config[CONF_DEVICE]

    ensure_via_device_exists(hass, specifications, config_entry)
    device_info = device_info_from_specifications(specifications)

    if config_entry_id is not None and device_info is not None:
        if via_device_id := _resolve_via_device_id(
            hass, specifications, config_entry, device_info
        ):
            device_info.via_device_id = via_device_id
        device = device_registry.async_get_or_create_from_info(
            config_entry_id=config_entry_id, device_info=device_info
        )

    return device.id if device else None


@callback
def async_removed_from_device(
    event: Event[EventDeviceRegistryUpdatedData],
) -> bool:
    """Check if the passed event indicates MQTT was removed from a device.

    A device is associated with a single config entry, so MQTT is removed from a
    device only when the device itself is removed.
    """
    return event.data["action"] == "remove"
