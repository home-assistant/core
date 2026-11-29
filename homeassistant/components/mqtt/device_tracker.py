"""Support for tracking MQTT enabled devices identified."""

from collections.abc import Callable
import logging
from typing import TYPE_CHECKING, Any, override

import probatio

from homeassistant.components import device_tracker
from homeassistant.components.device_tracker import (
    DeviceTrackerEntityStateAttribute,
    SourceType,
    TrackerEntity,
    TrackerEntityStateAttribute,
)
from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_NAME,
    CONF_VALUE_TEMPLATE,
    STATE_HOME,
    STATE_NOT_HOME,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.service_info.mqtt import ReceivePayloadType
from homeassistant.helpers.typing import ConfigType, VolSchemaType

from . import subscription
from .config import MQTT_BASE_SCHEMA
from .const import (
    CONF_JSON_ATTRS_TEMPLATE,
    CONF_JSON_ATTRS_TOPIC,
    CONF_PAYLOAD_RESET,
    CONF_STATE_TOPIC,
)
from .entity import MqttEntity, async_setup_entity_entry_helper
from .models import MqttValueTemplate, ReceiveMessage
from .schemas import MQTT_ENTITY_COMMON_SCHEMA
from .util import valid_subscribe_topic

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

CONF_PAYLOAD_HOME = "payload_home"
CONF_PAYLOAD_NOT_HOME = "payload_not_home"
CONF_SOURCE_TYPE = "source_type"

DEFAULT_PAYLOAD_RESET = "None"
DEFAULT_SOURCE_TYPE = SourceType.GPS

DOCS_URL_IN_ZONES = (
    "https://www.home-assistant.io/integrations/device_tracker.mqtt/#in_zones"
)
STATE_TOPIC_BREAKS_IN_HA_VERSION = "2027.7.0"


def valid_config(config: ConfigType) -> ConfigType:
    """Check if there is a state topic or json_attributes_topic."""
    if CONF_STATE_TOPIC not in config and CONF_JSON_ATTRS_TOPIC not in config:
        raise probatio.Invalid(
            f"Invalid device tracker config, missing"
            f" {CONF_STATE_TOPIC} or"
            f" {CONF_JSON_ATTRS_TOPIC}, got: {config}"
        )
    if CONF_STATE_TOPIC in config:
        _LOGGER.warning(
            "The 'state_topic' option for MQTT device tracker is deprecated and "
            "will be removed in Home Assistant %s, please use the `in_zones` "
            "attribute via `json_attributes_topic` instead, see %s. Got %s",
            STATE_TOPIC_BREAKS_IN_HA_VERSION,
            DOCS_URL_IN_ZONES,
            config,
        )
    return config


# The state_topic option is logged by valid_config with a link to the docs
DEPRECATED_STATE_TOPIC_OPTIONS = probatio.All(
    *(
        cv.deprecated(option, breaks_in_ha_version=STATE_TOPIC_BREAKS_IN_HA_VERSION)
        for option in (
            CONF_VALUE_TEMPLATE,
            CONF_PAYLOAD_HOME,
            CONF_PAYLOAD_NOT_HOME,
            CONF_PAYLOAD_RESET,
        )
    )
)


PLATFORM_SCHEMA_MODERN_BASE = MQTT_BASE_SCHEMA.extend(
    {
        probatio.Optional(CONF_STATE_TOPIC): valid_subscribe_topic,
        probatio.Optional(CONF_VALUE_TEMPLATE): cv.template,
        probatio.Optional(CONF_NAME): probatio.Any(cv.string, None),
        probatio.Optional(CONF_PAYLOAD_HOME): cv.string,
        probatio.Optional(CONF_PAYLOAD_NOT_HOME): cv.string,
        probatio.Optional(CONF_PAYLOAD_RESET): cv.string,
        probatio.Optional(
            CONF_SOURCE_TYPE, default=DEFAULT_SOURCE_TYPE
        ): probatio.Coerce(SourceType),
    },
).extend(MQTT_ENTITY_COMMON_SCHEMA.schema)

PLATFORM_SCHEMA_MODERN = probatio.All(
    PLATFORM_SCHEMA_MODERN_BASE, valid_config, DEPRECATED_STATE_TOPIC_OPTIONS
)

DISCOVERY_SCHEMA = probatio.All(
    PLATFORM_SCHEMA_MODERN_BASE.extend({}, extra=probatio.REMOVE_EXTRA),
    valid_config,
    DEPRECATED_STATE_TOPIC_OPTIONS,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up MQTT event through YAML and through MQTT discovery."""
    async_setup_entity_entry_helper(
        hass,
        config_entry,
        MqttDeviceTracker,
        device_tracker.DOMAIN,
        async_add_entities,
        DISCOVERY_SCHEMA,
        PLATFORM_SCHEMA_MODERN,
    )


class MqttDeviceTracker(MqttEntity, TrackerEntity):
    """Representation of a device tracker using MQTT."""

    _default_name = None
    _entity_id_format = device_tracker.ENTITY_ID_FORMAT
    _location_name: str | None = None
    _payloads: dict[str, str]
    _value_template: Callable[[ReceivePayloadType], ReceivePayloadType]

    @staticmethod
    @override
    def config_schema() -> VolSchemaType:
        """Return the config schema."""
        return DISCOVERY_SCHEMA

    @override
    def _setup_from_config(self, config: ConfigType) -> None:
        """(Re)Setup the entity."""
        self._payloads = {
            CONF_PAYLOAD_HOME: config.get(CONF_PAYLOAD_HOME, STATE_HOME),
            CONF_PAYLOAD_NOT_HOME: config.get(CONF_PAYLOAD_NOT_HOME, STATE_NOT_HOME),
            CONF_PAYLOAD_RESET: config.get(CONF_PAYLOAD_RESET, DEFAULT_PAYLOAD_RESET),
        }
        self._value_template = MqttValueTemplate(
            config.get(CONF_VALUE_TEMPLATE), entity=self
        ).async_render_with_possible_json_value
        self._attr_source_type = config[CONF_SOURCE_TYPE]

    @callback
    def _tracker_message_received(self, msg: ReceiveMessage) -> None:
        """Handle new MQTT messages."""
        payload = self._value_template(msg.payload)
        if not payload.strip():  # No output from template, ignore
            _LOGGER.debug(
                "Ignoring empty payload '%s' after rendering for topic %s",
                payload,
                msg.topic,
            )
            return
        if payload == self._payloads[CONF_PAYLOAD_HOME]:
            self._attr_location_name = STATE_HOME
        elif payload == self._payloads[CONF_PAYLOAD_NOT_HOME]:
            self._attr_location_name = STATE_NOT_HOME
        elif payload == self._payloads[CONF_PAYLOAD_RESET]:
            self._attr_location_name = None
        else:
            if TYPE_CHECKING:
                assert isinstance(msg.payload, str)
            self._attr_location_name = msg.payload

    @callback
    @override
    def _prepare_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        self.add_subscription(
            CONF_STATE_TOPIC, self._tracker_message_received, {"_attr_location_name"}
        )

    @override
    async def _subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        subscription.async_subscribe_topics_internal(self.hass, self._sub_state)

    @callback
    @override
    def _process_update_extra_state_attributes(
        self, extra_state_attributes: dict[str, Any]
    ) -> None:
        """Extract the location or zone from the extra state attributes."""
        if (
            EntityStateAttribute.LATITUDE in extra_state_attributes
            or EntityStateAttribute.LONGITUDE in extra_state_attributes
        ):
            latitude: float | None
            longitude: float | None
            gps_accuracy: float
            if isinstance(
                latitude := extra_state_attributes.get(EntityStateAttribute.LATITUDE),
                (int, float),
            ) and isinstance(
                longitude := extra_state_attributes.get(EntityStateAttribute.LONGITUDE),
                (int, float),
            ):
                self._attr_latitude = latitude
                self._attr_longitude = longitude
                self._attr_in_zones = None
            else:
                # Invalid or incomplete coordinates, reset location
                self._attr_latitude = None
                self._attr_longitude = None
                self._attr_in_zones = None
                _LOGGER.warning(
                    "Extra state attributes received at %s and template %s "
                    "contain invalid or incomplete location info. Got %s",
                    self._config.get(CONF_JSON_ATTRS_TOPIC),
                    self._config.get(CONF_JSON_ATTRS_TEMPLATE),
                    extra_state_attributes,
                )

            if TrackerEntityStateAttribute.GPS_ACCURACY in extra_state_attributes:
                if isinstance(
                    gps_accuracy := extra_state_attributes[
                        TrackerEntityStateAttribute.GPS_ACCURACY
                    ],
                    (int, float),
                ):
                    self._attr_location_accuracy = gps_accuracy
                else:
                    _LOGGER.warning(
                        "Extra state attributes received at %s and template %s "
                        "contain invalid GPS accuracy setting, "
                        "gps_accuracy was set to 0 as the default. Got %s",
                        self._config.get(CONF_JSON_ATTRS_TOPIC),
                        self._config.get(CONF_JSON_ATTRS_TEMPLATE),
                        extra_state_attributes,
                    )
                    self._attr_location_accuracy = 0

            else:
                self._attr_location_accuracy = 0
        elif DeviceTrackerEntityStateAttribute.IN_ZONES in extra_state_attributes:
            attr_in_zones: list[str] | Any = extra_state_attributes[
                DeviceTrackerEntityStateAttribute.IN_ZONES
            ]
            if not isinstance(attr_in_zones, list):
                _LOGGER.warning(
                    "Extra state attributes received at %s and template %s "
                    "contains invalid in_zones attribute, "
                    "expected a list of strings. Got %s",
                    self._config.get(CONF_JSON_ATTRS_TOPIC),
                    self._config.get(CONF_JSON_ATTRS_TEMPLATE),
                    extra_state_attributes,
                )
                return
            self._attr_latitude = None
            self._attr_longitude = None
            zone_entity_ids = set(self.hass.states.async_entity_ids(ZONE_DOMAIN))
            self._attr_in_zones = [
                zone_id
                for zone_id in dict.fromkeys(str(zone) for zone in attr_in_zones)
                if zone_id in zone_entity_ids
            ]

        self._attr_extra_state_attributes = {
            attribute: value
            for attribute, value in extra_state_attributes.items()
            if attribute
            not in {
                TrackerEntityStateAttribute.GPS_ACCURACY,
                DeviceTrackerEntityStateAttribute.IN_ZONES,
                EntityStateAttribute.LATITUDE,
                EntityStateAttribute.LONGITUDE,
            }
        }
