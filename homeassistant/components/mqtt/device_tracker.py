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
from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN, ENTITY_ID_HOME
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_NAME,
    CONF_VALUE_TEMPLATE,
    STATE_HOME,
    STATE_NOT_HOME,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.service_info.mqtt import ReceivePayloadType
from homeassistant.helpers.typing import ConfigType, VolSchemaType

from . import subscription
from .config import MQTT_BASE_SCHEMA
from .const import (
    ATTR_DISCOVERY_TOPIC,
    CONF_JSON_ATTRS_TEMPLATE,
    CONF_JSON_ATTRS_TOPIC,
    CONF_PAYLOAD_RESET,
    CONF_STATE_TOPIC,
    DEPRECATED_DEVICE_TRACKER_STATE_TOPIC_ISSUE_PREFIX,
    DOMAIN,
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
DEPRECATED_STATE_TOPIC_OPTIONS = (
    CONF_STATE_TOPIC,
    CONF_VALUE_TEMPLATE,
    CONF_PAYLOAD_HOME,
    CONF_PAYLOAD_NOT_HOME,
    CONF_PAYLOAD_RESET,
)


def valid_config(config: ConfigType) -> ConfigType:
    """Check if there is a state topic or json_attributes_topic."""
    if CONF_STATE_TOPIC not in config and CONF_JSON_ATTRS_TOPIC not in config:
        raise probatio.Invalid(
            f"Invalid device tracker config, missing"
            f" {CONF_STATE_TOPIC} or"
            f" {CONF_JSON_ATTRS_TOPIC}, got: {config}"
        )
    return config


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

PLATFORM_SCHEMA_MODERN = probatio.All(PLATFORM_SCHEMA_MODERN_BASE, valid_config)

DISCOVERY_SCHEMA = probatio.All(
    PLATFORM_SCHEMA_MODERN_BASE.extend({}, extra=probatio.REMOVE_EXTRA), valid_config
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
    _in_zones_from_state_topic = False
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
        if CONF_STATE_TOPIC not in config:
            # Do not keep a location received on a removed state topic
            self._attr_location_name = None
            self._async_set_home_in_zones(False)

    @override
    async def mqtt_async_added_to_hass(self) -> None:
        """Report the use of the deprecated state topic options."""
        if (discovery_data := self._discovery_data) is not None:
            if deprecated_options := self._deprecated_state_topic_options():
                _LOGGER.warning(
                    "The MQTT device tracker %s, discovered on topic %s, uses the"
                    " deprecated option(s) %s, which will stop working in Home"
                    " Assistant %s. Update the discovery payload to publish the"
                    " `in_zones` attribute via `json_attributes_topic` instead,"
                    " see %s",
                    self.entity_id,
                    discovery_data[ATTR_DISCOVERY_TOPIC],
                    ", ".join(deprecated_options),
                    STATE_TOPIC_BREAKS_IN_HA_VERSION,
                    DOCS_URL_IN_ZONES,
                )
            return
        self._async_update_deprecated_state_topic_issue()

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Update the entity ID in the deprecated state topic repair issue."""
        super().async_entity_id_changed(old_entity_id)
        if self._discovery_data is None:
            self._async_update_deprecated_state_topic_issue()

    def _deprecated_state_topic_options(self) -> list[str]:
        """Return the deprecated state topic options in the config."""
        return [
            option
            for option in DEPRECATED_STATE_TOPIC_OPTIONS
            if option in self._config
        ]

    @callback
    def _async_update_deprecated_state_topic_issue(self) -> None:
        """Create or delete the repair issue for a manually configured tracker."""
        # Keyed on the registry entry so a rename keeps the ignored state
        issue_key = (
            self.registry_entry.id
            if self.registry_entry is not None
            else self.entity_id
        )
        issue_id = f"{DEPRECATED_DEVICE_TRACKER_STATE_TOPIC_ISSUE_PREFIX}{issue_key}"
        if not (deprecated_options := self._deprecated_state_topic_options()):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version=STATE_TOPIC_BREAKS_IN_HA_VERSION,
            config_entry_id=self._config_entry.entry_id,
            is_fixable=False,
            issue_domain=device_tracker.DOMAIN,
            learn_more_url=DOCS_URL_IN_ZONES,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_device_tracker_state_topic",
            translation_placeholders={
                "entity_id": self.entity_id,
                "options": ", ".join(f"`{option}`" for option in deprecated_options),
                "breaks_in_ha_version": STATE_TOPIC_BREAKS_IN_HA_VERSION,
            },
        )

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
        is_home = payload == self._payloads[CONF_PAYLOAD_HOME]
        if is_home:
            self._attr_location_name = STATE_HOME
        elif payload == self._payloads[CONF_PAYLOAD_NOT_HOME]:
            self._attr_location_name = STATE_NOT_HOME
        elif payload == self._payloads[CONF_PAYLOAD_RESET]:
            self._attr_location_name = None
        else:
            if TYPE_CHECKING:
                assert isinstance(msg.payload, str)
            self._attr_location_name = msg.payload
        self._async_set_home_in_zones(is_home)

    def _async_set_home_in_zones(self, is_home: bool) -> None:
        """Report `zone.home` in `in_zones` for a deprecated `home` state payload.

        Only applies when the location is not set through `json_attributes_topic`.
        """
        if (
            is_home
            and self._attr_in_zones is None
            and self._attr_latitude is None
            and self._attr_longitude is None
        ):
            self._attr_in_zones = [ENTITY_ID_HOME]
            self._in_zones_from_state_topic = True
        elif not is_home and self._in_zones_from_state_topic:
            self._attr_in_zones = None
            self._in_zones_from_state_topic = False

    @callback
    @override
    def _prepare_subscribe_topics(self) -> None:
        """(Re)Subscribe to topics."""
        self.add_subscription(
            CONF_STATE_TOPIC,
            self._tracker_message_received,
            {"_attr_location_name", "_attr_in_zones"},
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
            self._in_zones_from_state_topic = False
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
            self._in_zones_from_state_topic = False
            self._attr_latitude = None
            self._attr_longitude = None
            attr_in_zones: list[str] | Any = extra_state_attributes[
                DeviceTrackerEntityStateAttribute.IN_ZONES
            ]
            if not isinstance(attr_in_zones, list):
                # Invalid zones, reset location
                self._attr_in_zones = None
                _LOGGER.warning(
                    "Extra state attributes received at %s and template %s "
                    "contains invalid in_zones attribute, "
                    "expected a list of strings. Got %s",
                    self._config.get(CONF_JSON_ATTRS_TOPIC),
                    self._config.get(CONF_JSON_ATTRS_TEMPLATE),
                    extra_state_attributes,
                )
            else:
                zone_ids = list(dict.fromkeys(str(zone) for zone in attr_in_zones))
                # Zones that do not exist yet are skipped by TrackerEntity
                self._attr_in_zones = [
                    zone_id
                    for zone_id in zone_ids
                    if zone_id.startswith(f"{ZONE_DOMAIN}.")
                ]
                if unknown_zones := [
                    zone_id
                    for zone_id in zone_ids
                    if zone_id not in self._attr_in_zones
                    or self.hass.states.get(zone_id) is None
                ]:
                    _LOGGER.debug(
                        "Extra state attributes received at %s and template %s "
                        "contain in_zones that do not match an existing zone "
                        "entity ID: %s",
                        self._config.get(CONF_JSON_ATTRS_TOPIC),
                        self._config.get(CONF_JSON_ATTRS_TEMPLATE),
                        unknown_zones,
                    )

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
