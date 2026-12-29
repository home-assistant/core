"""Representation of Z-Wave binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from typing import TYPE_CHECKING, cast, override

from zwave_js_server.const import CommandClass
from zwave_js_server.const.command_class.lock import DOOR_STATUS_PROPERTY
from zwave_js_server.const.command_class.notification import (
    CC_SPECIFIC_NOTIFICATION_TYPE,
    AccessControlNotificationEvent,
    Co2AlarmNotificationEvent,
    CoAlarmNotificationEvent,
    EmergencyAlarmNotificationEvent,
    GasAlarmNotificationEvent,
    HeatAlarmNotificationEvent,
    HomeSecurityNotificationEvent,
    NotificationEvent,
    NotificationType,
    PowerManagementNotificationEvent,
    SirenNotificationEvent,
    SmokeAlarmNotificationEvent,
    SystemNotificationEvent,
    WaterAlarmNotificationEvent,
)
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.value import (
    ConfigurationValue,
    ConfigurationValueType,
    Value as ZwaveValue,
)

from homeassistant.components.automation import automations_with_entity
from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.components.script import scripts_with_entity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import Undefined

from .const import CONFIG_PARAMETER_READABLE_VALUE_SCHEMA, DOMAIN
from .entity import NewZwaveDiscoveryInfo, ZWaveBaseEntity
from .helpers import (
    get_device_id,
    get_opening_state_notification_value,
    get_unique_id,
    is_opening_state_notification_value,
)
from .models import (
    FirmwareVersionRange,
    NewZWaveDiscoverySchema,
    ValueType,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0


NOTIFICATION_SMOKE_ALARM = "1"
NOTIFICATION_CARBON_MONOOXIDE = "2"
NOTIFICATION_CARBON_DIOXIDE = "3"
NOTIFICATION_HEAT = "4"
NOTIFICATION_WATER = "5"
NOTIFICATION_ACCESS_CONTROL = "6"
NOTIFICATION_HOME_SECURITY = "7"
NOTIFICATION_POWER_MANAGEMENT = "8"
NOTIFICATION_SYSTEM = "9"
NOTIFICATION_EMERGENCY = "10"
NOTIFICATION_SIREN = "14"
NOTIFICATION_WATER_VALVE = "15"
NOTIFICATION_GAS = "18"

# Generic device classes where heat notifications represent primary
# functionality rather than diagnostic.
# https://github.com/zwave-js/backlog/issues/119#issuecomment-3096168116
HEAT_PRIMARY_DEVICE_CLASSES: set[str | int] = {
    "Appliance",
    "Notification Sensor",
    "Thermostat",
    "Multilevel Sensor",
    "Alarm Sensor",
}

# Water Valve state keys can't be used to tell the variables apart:
# zwave-js replaces the state id with the enum values for the operation
# and current alarm variables.
WATER_VALVE_VALVE_OPERATION_PROPERTY_KEY = "Valve operation status"
WATER_VALVE_MASTER_VALVE_OPERATION_PROPERTY_KEY = "Master valve operation status"
WATER_VALVE_OPERATION_PROPERTY_KEYS: set[str | int | None] = {
    WATER_VALVE_VALVE_OPERATION_PROPERTY_KEY,
    WATER_VALVE_MASTER_VALVE_OPERATION_PROPERTY_KEY,
}
WATER_VALVE_PROBLEM_PROPERTY_KEYS: set[str | int | None] = {
    "Valve short circuit status",
    "Master valve short circuit status",
    "Valve current alarm status",
    "Master valve current alarm status",
    "Valve jammed status",
}

# Deprecated/legacy synthetic Access Control door state notification
# event IDs that don't exist in zwave-js-server
ACCESS_CONTROL_DOOR_STATE_OPEN_REGULAR = 5632
ACCESS_CONTROL_DOOR_STATE_OPEN_TILT = 5633


# Numeric State values used by the Opening state notification variable.
class OpeningState(IntEnum):
    """Opening state values exposed by Access Control notifications."""

    CLOSED = 0
    OPEN = 1
    TILTED = 2


# parse_opening_state helpers.
def _opening_state_is_closed(opening_state: OpeningState) -> bool:
    """Return if Opening state represents closed."""
    return opening_state is OpeningState.CLOSED


def _opening_state_is_open(opening_state: OpeningState) -> bool:
    """Return if Opening state represents open."""
    return opening_state is OpeningState.OPEN


def _opening_state_is_open_or_tilted(opening_state: OpeningState) -> bool:
    """Return if Opening state represents open or tilted."""
    return opening_state in (OpeningState.OPEN, OpeningState.TILTED)


def _opening_state_is_tilted(opening_state: OpeningState) -> bool:
    """Return if Opening state represents tilted."""
    return opening_state is OpeningState.TILTED


def _notification_is_on(value: ZwaveValue, state_key: str) -> bool | None:
    """Return if a notification value is in the given state."""
    if value.value is None:
        return None
    return int(value.value) == int(state_key)


def _notification_is_on_if_known_state(
    value: ZwaveValue, state_key: str
) -> bool | None:
    """Return if a notification value is in the given state, unknown if invalid."""
    if value.value is not None and str(int(value.value)) not in value.metadata.states:
        return None
    return _notification_is_on(value, state_key)


@dataclass(frozen=True, kw_only=True)
class NotificationZWaveJSEntityDescription(BinarySensorEntityDescription):
    """Represent a Z-Wave JS binary sensor entity description."""

    not_states: set[NotificationEvent | int] = field(default_factory=lambda: {0})
    states: set[NotificationEvent | int] | None = None
    is_on_fn: Callable[[ZwaveValue, str], bool | None] = _notification_is_on


@dataclass(frozen=True, kw_only=True)
class KnownStateNotificationZWaveJSEntityDescription(
    NotificationZWaveJSEntityDescription
):
    """Describe a notification binary sensor that is unknown for invalid values."""

    is_on_fn: Callable[[ZwaveValue, str], bool | None] = (
        _notification_is_on_if_known_state
    )


@dataclass(frozen=True, kw_only=True)
class PropertyZWaveJSEntityDescription(BinarySensorEntityDescription):
    """Represent the entity description for property name sensors."""

    on_states: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class OpeningStateZWaveJSEntityDescription(BinarySensorEntityDescription):
    """Describe an Access Control binary sensor from Opening state."""

    state_key: int
    parse_opening_state: Callable[[OpeningState], bool]


@dataclass(frozen=True, kw_only=True)
class LegacyDoorStateRepairDescription:
    """Describe how a legacy door state entity should be migrated."""

    issue_translation_key: str
    replacement_state_key: OpeningState


LEGACY_DOOR_STATE_REPAIR_DESCRIPTIONS: dict[str, LegacyDoorStateRepairDescription] = {
    "legacy_access_control_door_state_simple_open": LegacyDoorStateRepairDescription(
        issue_translation_key="deprecated_legacy_door_open_state",
        replacement_state_key=OpeningState.OPEN,
    ),
    "legacy_access_control_door_state_open": LegacyDoorStateRepairDescription(
        issue_translation_key="deprecated_legacy_door_open_state",
        replacement_state_key=OpeningState.OPEN,
    ),
    "legacy_access_control_door_state_open_regular": LegacyDoorStateRepairDescription(
        issue_translation_key="deprecated_legacy_door_open_state",
        replacement_state_key=OpeningState.OPEN,
    ),
    "legacy_access_control_door_state_open_tilt": LegacyDoorStateRepairDescription(
        issue_translation_key="deprecated_legacy_door_tilt_state",
        replacement_state_key=OpeningState.TILTED,
    ),
    "legacy_access_control_door_tilt_state_tilted": LegacyDoorStateRepairDescription(
        issue_translation_key="deprecated_legacy_door_tilt_state",
        replacement_state_key=OpeningState.TILTED,
    ),
}

LEGACY_DOOR_STATE_REPAIR_ISSUE_KEYS = frozenset(
    {
        description.issue_translation_key
        for description in LEGACY_DOOR_STATE_REPAIR_DESCRIPTIONS.values()
    }
)

DEPRECATED_MAINS_DISCONNECTED_ISSUE_KEY = "deprecated_mains_disconnected"

# DEPRECATED: duplicate of the AC mains re-connected PLUG sensor with the
# opposite state. To be removed in 2027.7.
DEPRECATED_MAINS_DISCONNECTED_DESCRIPTION = NotificationZWaveJSEntityDescription(
    # NotificationType 8: Power Management - State Id 2 (Mains disconnected)
    key=NOTIFICATION_POWER_MANAGEMENT,
    states={PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_DISCONNECTED},
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
)


# Also used by the fallback notification sensor discovery schema to skip
# values that are exposed as binary sensors.
@callback
def is_valid_notification_binary_sensor(value: ZwaveValue) -> bool:
    """Return if the notification CC Value is valid as binary sensor."""
    if not value.metadata.states:
        return False
    # Defensive: Z-Wave JS doesn't define stateless Notification CC values.
    # If one shows up, don't create binary sensors for it. Not every
    # notification schema sets allow_multi, so the event platform may not get
    # the value either.
    if value.metadata.stateful is False:
        return False
    # Opening state is handled by dedicated discovery schemas
    if is_opening_state_notification_value(value):
        return False
    return len(value.metadata.states) > 1


@callback
def _async_format_automation_script_items(
    ent_reg: er.EntityRegistry,
    entity_automations: list[str],
    entity_scripts: list[str],
) -> str:
    """Return a Markdown list of links to the automations and scripts."""
    items = []
    for domain, entity_ids in (
        ("automation", entity_automations),
        ("script", entity_scripts),
    ):
        for eid in entity_ids:
            item = ent_reg.async_get(eid)
            if item:
                items.append(
                    f"- [{item.name or item.original_name or eid}]"
                    f"(/config/{domain}/edit/{item.unique_id})"
                )
            else:
                items.append(f"- {eid}")
    return "\n".join(items)


@callback
def _async_delete_legacy_entity_repairs(hass: HomeAssistant, entity_id: str) -> None:
    """Delete all stale legacy door state repair issues for an entity."""
    for issue_key in LEGACY_DOOR_STATE_REPAIR_ISSUE_KEYS:
        async_delete_issue(hass, DOMAIN, f"{issue_key}.{entity_id}")


@callback
def _async_check_legacy_entity_repair(
    hass: HomeAssistant,
    driver: Driver,
    entity: ZWaveLegacyDoorStateBinarySensor,
) -> None:
    """Schedule a repair issue check once HA has fully started."""

    @callback
    def _async_do_check(hass: HomeAssistant) -> None:
        """Create or delete a repair issue for a deprecated legacy door state entity."""
        ent_reg = er.async_get(hass)
        if entity.unique_id is None:
            return
        entity_id = ent_reg.async_get_entity_id(
            BINARY_SENSOR_DOMAIN, DOMAIN, entity.unique_id
        )
        if entity_id is None:
            return

        repair_description = LEGACY_DOOR_STATE_REPAIR_DESCRIPTIONS.get(
            entity.entity_description.key
        )
        if repair_description is None:
            _async_delete_legacy_entity_repairs(hass, entity_id)
            return

        entity_entry = ent_reg.async_get(entity_id)
        if entity_entry is None or entity_entry.disabled:
            _async_delete_legacy_entity_repairs(hass, entity_id)
            return

        entity_automations = automations_with_entity(hass, entity_id)
        entity_scripts = scripts_with_entity(hass, entity_id)
        if not entity_automations and not entity_scripts:
            _async_delete_legacy_entity_repairs(hass, entity_id)
            return

        opening_state_value = get_opening_state_notification_value(
            entity.info.node, entity.info.primary_value.endpoint
        )
        if opening_state_value is None:
            _async_delete_legacy_entity_repairs(hass, entity_id)
            return

        replacement_unique_id = (
            f"{driver.controller.home_id}.{opening_state_value.value_id}."
            f"{repair_description.replacement_state_key}"
        )
        replacement_entity_id = ent_reg.async_get_entity_id(
            BINARY_SENSOR_DOMAIN, DOMAIN, replacement_unique_id
        )
        if replacement_entity_id is None:
            _async_delete_legacy_entity_repairs(hass, entity_id)
            return

        async_create_issue(
            hass,
            DOMAIN,
            f"{repair_description.issue_translation_key}.{entity_id}",
            config_entry_id=entity_entry.config_entry_id,
            is_fixable=False,
            is_persistent=False,
            severity=IssueSeverity.WARNING,
            translation_key=repair_description.issue_translation_key,
            translation_placeholders={
                "entity_id": entity_id,
                "entity_name": (
                    entity_entry.name or entity_entry.original_name or entity_id
                ),
                "replacement_entity_id": replacement_entity_id,
                "items": _async_format_automation_script_items(
                    ent_reg, entity_automations, entity_scripts
                ),
            },
        )

    async_at_started(hass, _async_do_check)


@callback
def _async_check_deprecated_mains_disconnected_repair(
    hass: HomeAssistant,
    driver: Driver,
    entity: ZWaveNotificationBinarySensor,
) -> None:
    """Schedule a repair issue check once HA has fully started."""

    @callback
    def _async_do_check(hass: HomeAssistant) -> None:
        """Create or delete a repair issue for a deprecated mains disconnected entity."""
        ent_reg = er.async_get(hass)
        if TYPE_CHECKING:
            assert entity.unique_id is not None
        entity_id = ent_reg.async_get_entity_id(
            BINARY_SENSOR_DOMAIN, DOMAIN, entity.unique_id
        )
        if entity_id is None:
            return
        issue_id = f"{DEPRECATED_MAINS_DISCONNECTED_ISSUE_KEY}.{entity_id}"

        entity_entry = ent_reg.async_get(entity_id)
        if entity_entry is None or entity_entry.disabled:
            async_delete_issue(hass, DOMAIN, issue_id)
            return

        entity_automations = automations_with_entity(hass, entity_id)
        entity_scripts = scripts_with_entity(hass, entity_id)
        if not entity_automations and not entity_scripts:
            async_delete_issue(hass, DOMAIN, issue_id)
            return

        replacement_unique_id = (
            f"{get_unique_id(driver, entity.info.primary_value.value_id)}."
            f"{PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED}"
        )
        replacement_entity_id = ent_reg.async_get_entity_id(
            BINARY_SENSOR_DOMAIN, DOMAIN, replacement_unique_id
        )
        if replacement_entity_id is None:
            async_delete_issue(hass, DOMAIN, issue_id)
            return

        async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version="2027.7.0",
            config_entry_id=entity_entry.config_entry_id,
            is_fixable=False,
            is_persistent=False,
            severity=IssueSeverity.WARNING,
            translation_key=DEPRECATED_MAINS_DISCONNECTED_ISSUE_KEY,
            translation_placeholders={
                "entity_id": entity_id,
                "entity_name": (
                    entity_entry.name or entity_entry.original_name or entity_id
                ),
                "replacement_entity_id": replacement_entity_id,
                "items": _async_format_automation_script_items(
                    ent_reg, entity_automations, entity_scripts
                ),
            },
        )

    async_at_started(hass, _async_do_check)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave binary sensor from config entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_binary_sensor(info: NewZwaveDiscoveryInfo) -> None:
        """Add Z-Wave Binary Sensor."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        entities: list[Entity] = []

        if (
            info.entity_class is ZWaveNotificationBinarySensor
            and isinstance(
                info.entity_description, NotificationZWaveJSEntityDescription
            )
            and is_valid_notification_binary_sensor(info.primary_value)
        ):
            notification_entities = [
                ZWaveNotificationBinarySensor(config_entry, driver, info, state_key)
                for state_key in info.primary_value.metadata.states
                if int(state_key) not in info.entity_description.not_states
                and (
                    not info.entity_description.states
                    or int(state_key) in info.entity_description.states
                )
            ]
            entities.extend(notification_entities)
            if info.entity_description is DEPRECATED_MAINS_DISCONNECTED_DESCRIPTION:
                for notification_entity in notification_entities:
                    _async_check_deprecated_mains_disconnected_repair(
                        hass, driver, notification_entity
                    )
        elif info.entity_class is ZWaveBooleanBinarySensor:
            entities.append(ZWaveBooleanBinarySensor(config_entry, driver, info))
        elif info.entity_class is ZWaveOpeningStateBinarySensor and isinstance(
            info.entity_description, OpeningStateZWaveJSEntityDescription
        ):
            entities.append(ZWaveOpeningStateBinarySensor(config_entry, driver, info))
        elif info.entity_class is ZWaveLegacyDoorStateBinarySensor:
            entity = ZWaveLegacyDoorStateBinarySensor(config_entry, driver, info)
            entities.append(entity)
            _async_check_legacy_entity_repair(hass, driver, entity)
        elif info.entity_class is ZWavePropertyBinarySensor and isinstance(
            info.entity_description, PropertyZWaveJSEntityDescription
        ):
            entities.append(ZWavePropertyBinarySensor(config_entry, driver, info))
        elif info.entity_class is ZWaveConfigParameterBinarySensor:
            entities.append(
                ZWaveConfigParameterBinarySensor(config_entry, driver, info)
            )

        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{BINARY_SENSOR_DOMAIN}",
            async_add_binary_sensor,
        )
    )


class ZWaveBooleanBinarySensor(ZWaveBaseEntity, BinarySensorEntity):
    """Representation of a Z-Wave binary_sensor."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveBooleanBinarySensor entity."""
        super().__init__(config_entry, driver, info)

        if info.entity_description.name is Undefined:
            self._attr_name = self.generate_name(include_value_name=True)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the sensor is on or off."""
        if self.info.primary_value.value is None:
            return None
        return bool(self.info.primary_value.value)


class ZWaveNotificationBinarySensor(ZWaveBaseEntity, BinarySensorEntity):
    """Representation of a Z-Wave binary_sensor from Notification CommandClass."""

    entity_description: NotificationZWaveJSEntityDescription

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
        state_key: str,
    ) -> None:
        """Initialize a ZWaveNotificationBinarySensor entity."""
        super().__init__(config_entry, driver, info)
        self.state_key = state_key

        # Notification sensors are named after their notification state. A
        # description may set its own name to override that.
        if self.entity_description.name is Undefined:
            self._attr_name = self.generate_name(
                alternate_value_name=self.info.primary_value.metadata.states[
                    self.state_key
                ]
            )
        self._attr_unique_id = f"{self._attr_unique_id}.{self.state_key}"

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the sensor is on or off."""
        return self.entity_description.is_on_fn(self.info.primary_value, self.state_key)


class ZWaveLegacyDoorStateBinarySensor(ZWaveBaseEntity, BinarySensorEntity):
    """DEPRECATED: Legacy door state binary sensors.

    These entities exist purely for backwards compatibility with users who had
    door state binary sensors before the Opening state value was introduced.
    They are disabled by default when the Opening state value is present and
    should not be extended. State is derived from the Opening state notification
    value using the parse_opening_state function defined on the entity description.
    """

    entity_description: OpeningStateZWaveJSEntityDescription

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a legacy Door state binary sensor entity."""
        super().__init__(config_entry, driver, info)
        opening_state_value = get_opening_state_notification_value(
            self.info.node, self.info.primary_value.endpoint
        )
        assert opening_state_value is not None  # guaranteed by required_values schema
        self._opening_state_value_id = opening_state_value.value_id
        self.watched_value_ids.add(opening_state_value.value_id)
        self._attr_unique_id = (
            f"{self._attr_unique_id}.{self.entity_description.state_key}"
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the sensor is on or off."""
        value = self.info.node.values.get(self._opening_state_value_id)
        if value is None:
            return None
        opening_state = value.value
        if opening_state is None:
            return None
        try:
            return self.entity_description.parse_opening_state(
                OpeningState(int(opening_state))
            )
        except TypeError, ValueError:
            return None


class ZWaveOpeningStateBinarySensor(ZWaveBaseEntity, BinarySensorEntity):
    """Representation of a binary sensor derived from Opening state."""

    entity_description: OpeningStateZWaveJSEntityDescription
    _known_states: set[str]

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize an Opening state binary sensor entity."""
        super().__init__(config_entry, driver, info)
        self._known_states = set(info.primary_value.metadata.states or ())
        self._attr_unique_id = (
            f"{self._attr_unique_id}.{self.entity_description.state_key}"
        )

    @callback
    @override
    def should_rediscover_on_metadata_update(self) -> bool:
        """Check if metadata states require adding the Tilt entity."""
        return (
            # Open and Tilt entities share the same underlying Opening state value.
            # Only let the main Open entity trigger rediscovery when Tilt first
            # appears so we can add the missing sibling without recreating the
            # main entity and losing its registry customizations.
            str(OpeningState.TILTED) not in self._known_states
            and str(OpeningState.TILTED)
            in set(self.info.primary_value.metadata.states or ())
            and self.entity_description.state_key == OpeningState.OPEN
        )

    @override
    async def _async_remove_and_rediscover(self, value: ZwaveValue) -> None:
        """Trigger re-discovery while preserving the main Opening state entity."""
        assert self.device_entry is not None
        controller_events = (
            self.config_entry.runtime_data.driver_events.controller_events
        )

        # Unlike the base implementation, keep this entity in place so its
        # registry entry and user customizations survive metadata rediscovery.
        # discovered_value_ids is keyed by the node device id, not the child device id.
        node_device_id = dr.async_get_device_id_by_identifier(
            self.hass,
            get_device_id(self.driver, self.info.node),
            config_entry_id=self.config_entry.entry_id,
        )
        controller_events.discovered_value_ids[node_device_id].discard(value.value_id)
        node_events = controller_events.node_events
        value_updates_disc_info = node_events.value_updates_disc_info[
            value.node.node_id
        ]
        node_events.async_on_value_added(value_updates_disc_info, value)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the sensor is on or off."""
        value = self.info.primary_value.value
        if value is None:
            return None
        try:
            return self.entity_description.parse_opening_state(OpeningState(int(value)))
        except TypeError, ValueError:
            return None


class ZWavePropertyBinarySensor(ZWaveBaseEntity, BinarySensorEntity):
    """Representation of a Z-Wave binary_sensor from a property."""

    entity_description: PropertyZWaveJSEntityDescription

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWavePropertyBinarySensor entity."""
        super().__init__(config_entry, driver, info)
        self._attr_name = self.generate_name(include_value_name=True)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the sensor is on or off."""
        if self.info.primary_value.value is None:
            return None
        return self.info.primary_value.value in self.entity_description.on_states


class ZWaveConfigParameterBinarySensor(ZWaveBooleanBinarySensor):
    """Representation of a Z-Wave config parameter binary sensor."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveConfigParameterBinarySensor entity."""
        super().__init__(config_entry, driver, info)

        property_key_name = self.info.primary_value.property_key_name
        # Entity class attributes
        self._attr_name = self.generate_name(
            alternate_value_name=self.info.primary_value.property_name,
            additional_info=[property_key_name] if property_key_name else None,
        )


OPENING_STATE_NOTIFICATION_SCHEMA = ZWaveValueDiscoverySchema(
    command_class={CommandClass.NOTIFICATION},
    property={"Access Control"},
    property_key={"Opening state"},
    type={ValueType.NUMBER},
    any_available_cc_specific={
        (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
    },
)


def _is_read_only_boolean_config_parameter(value: ZwaveValue) -> bool:
    """Return if the Configuration CC value is a read-only boolean parameter."""
    return (
        not value.metadata.writeable
        and cast(ConfigurationValue, value).configuration_value_type
        == ConfigurationValueType.BOOLEAN
    )


DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    # Zooz ZSE43 Tilt/Shock Sensor. Its vibration sensor is reported
    # through the Home Security "Cover status" notification, so expose
    # that notification as a vibration sensor.
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        manufacturer_id={0x027A},
        product_id={0xE003},
        product_type={0x7000},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Home Security"},
            property_key={"Cover status"},
            type={ValueType.NUMBER},
            any_available_states_keys={3},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HOME_SECURITY)
            },
        ),
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 7: Home Security - State Id 3 (product cover removed)
            key=NOTIFICATION_HOME_SECURITY,
            name="Vibration",
            states={3},
            device_class=BinarySensorDeviceClass.VIBRATION,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Lock state"},
            type={ValueType.NUMBER},
            any_available_states_keys={1, 2, 3, 4},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 6: Access Control - State Id's 1, 2, 3, 4 (Lock)
            key=NOTIFICATION_ACCESS_CONTROL,
            states={1, 2, 3, 4},
            device_class=BinarySensorDeviceClass.LOCK,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Lock state"},
            type={ValueType.NUMBER},
            any_available_states_keys={11},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 6: Access Control - State Id's 11 (Lock jammed)
            key=NOTIFICATION_ACCESS_CONTROL,
            states={11},
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Opening state"},
            type={ValueType.NUMBER},
            any_available_states_keys={OpeningState.TILTED},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        # Also derive the main binary sensor from the same value ID
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="access_control_opening_state_tilted",
            name="Tilt",
            state_key=OpeningState.TILTED,
            parse_opening_state=_opening_state_is_tilted,
        ),
        entity_class=ZWaveOpeningStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Opening state"},
            type={ValueType.NUMBER},
            any_available_states_keys={OpeningState.OPEN},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="access_control_opening_state_open",
            state_key=OpeningState.OPEN,
            parse_opening_state=_opening_state_is_open_or_tilted,
            device_class=BinarySensorDeviceClass.DOOR,
        ),
        entity_class=ZWaveOpeningStateBinarySensor,
    ),
    # -------------------------------------------------------------------
    # DEPRECATED legacy Access Control door/window binary sensors.
    # These schemas exist only for backwards compatibility with users who
    # already have these entities registered. New integrations should use
    # the dedicated Opening state binary sensors instead. Do not add new
    # schemas here.
    # All schemas below use ZWaveLegacyDoorStateBinarySensor and are
    # disabled by default (entity_registry_enabled_default=False).
    # -------------------------------------------------------------------
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state (simple)"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_state_simple_open",
            name="Window/door is open",
            state_key=AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN,
            parse_opening_state=_opening_state_is_open_or_tilted,
            device_class=BinarySensorDeviceClass.DOOR,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state (simple)"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_CLOSED
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_state_simple_closed",
            name="Window/door is closed",
            state_key=AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_CLOSED,
            parse_opening_state=_opening_state_is_closed,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_state_open",
            name="Window/door is open",
            state_key=AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN,
            parse_opening_state=_opening_state_is_open,
            device_class=BinarySensorDeviceClass.DOOR,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_CLOSED
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_state_closed",
            name="Window/door is closed",
            state_key=AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_CLOSED,
            parse_opening_state=_opening_state_is_closed,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state"},
            type={ValueType.NUMBER},
            any_available_states_keys={ACCESS_CONTROL_DOOR_STATE_OPEN_REGULAR},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_state_open_regular",
            name="Window/door is open in regular position",
            state_key=ACCESS_CONTROL_DOOR_STATE_OPEN_REGULAR,
            parse_opening_state=_opening_state_is_open,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state"},
            type={ValueType.NUMBER},
            any_available_states_keys={ACCESS_CONTROL_DOOR_STATE_OPEN_TILT},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_state_open_tilt",
            name="Window/door is open in tilt position",
            state_key=ACCESS_CONTROL_DOOR_STATE_OPEN_TILT,
            parse_opening_state=_opening_state_is_tilted,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door tilt state"},
            type={ValueType.NUMBER},
            any_available_states_keys={OpeningState.OPEN},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        required_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=OpeningStateZWaveJSEntityDescription(
            key="legacy_access_control_door_tilt_state_tilted",
            name="Window/door is tilted",
            state_key=OpeningState.OPEN,
            parse_opening_state=_opening_state_is_tilted,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveLegacyDoorStateBinarySensor,
    ),
    # -------------------------------------------------------------------
    # Access Control door/window binary sensors for devices that do NOT have the
    # new "Opening state" notification value.
    #
    # Each property_key uses two schemas so that only the "open" state entity gets
    # device_class=DOOR, while the other state entities (e.g. "closed") do not.
    # The first schema uses allow_multi=True so it does not consume the value, allowing
    # the second schema to also match and create entities for the remaining states.
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state (simple)"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        absent_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            key=NOTIFICATION_ACCESS_CONTROL,
            states={AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN},
            device_class=BinarySensorDeviceClass.DOOR,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state (simple)"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        absent_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        entity_description=NotificationZWaveJSEntityDescription(
            key=NOTIFICATION_ACCESS_CONTROL,
            not_states={AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN},
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        absent_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            key=NOTIFICATION_ACCESS_CONTROL,
            states={AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN},
            device_class=BinarySensorDeviceClass.DOOR,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door state"},
            type={ValueType.NUMBER},
            any_available_states_keys={
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        absent_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        entity_description=NotificationZWaveJSEntityDescription(
            key=NOTIFICATION_ACCESS_CONTROL,
            not_states={AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN},
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            property_key={"Door tilt state"},
            type={ValueType.NUMBER},
            any_available_states_keys={OpeningState.OPEN},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        absent_values=[OPENING_STATE_NOTIFICATION_SCHEMA],
        entity_description=NotificationZWaveJSEntityDescription(
            key=NOTIFICATION_ACCESS_CONTROL,
            states={OpeningState.OPEN},
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Access Control"},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.ACCESS_CONTROL)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 6: Access Control - All other notification values.
            # not_states excludes states already handled by more specific schemas above,
            # so this catch-all only fires for genuinely unhandled property keys
            # (e.g. barrier, keypad, credential events).
            key=NOTIFICATION_ACCESS_CONTROL,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                0,
                # Lock state values (Lock state schemas
                # consume the value when state 11 is
                # available, but may not when state 11 is absent)
                1,
                2,
                3,
                4,
                11,
                # Door state (simple) / Door state values
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_OPEN,
                AccessControlNotificationEvent.DOOR_STATE_WINDOW_DOOR_IS_CLOSED,
                ACCESS_CONTROL_DOOR_STATE_OPEN_REGULAR,
                ACCESS_CONTROL_DOOR_STATE_OPEN_TILT,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    # -------------------------------------------------------------------
    NewZWaveDiscoverySchema(
        # Hoppe eHandle ConnectSense (0x0313:0x0701:0x0002) - window tilt sensor.
        # The window tilt state is exposed as a binary
        # sensor that is disabled by default
        # instead of a notification sensor. We enable that sensor and give it a name
        # that is more consistent with the other window related entities.
        platform=Platform.BINARY_SENSOR,
        manufacturer_id={0x0313},
        product_id={0x0002},
        product_type={0x0701},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_BINARY},
            property={"Tilt"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="window_door_is_tilted",
            name="Window/door is tilted",
            device_class=BinarySensorDeviceClass.WINDOW,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        # Fibaro FGMS001 Motion Sensor:
        # On firmware <= 2.8 the device supports Binary Sensor CC v1, which
        # does not give us any information about the type of the sensor.
        # As a result it is exposed via the generic "Any" sensor type,
        # which fits no other discovery schema.
        platform=Platform.BINARY_SENSOR,
        manufacturer_id={0x010F},
        product_type={0x0800, 0x0801, 0x8800},
        product_id={
            0x1001,
            0x1002,
            0x2001,
            0x2002,
            0x3001,
            0x3002,
            0x4001,
            0x4002,
            0x6001,
        },
        firmware_version_range=FirmwareVersionRange(max="2.8"),
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_BINARY},
            property={"Any"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="motion",
            name=None,
            device_class=BinarySensorDeviceClass.MOTION,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            property={"backup"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="battery_backup",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            property={"disconnected"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="battery_disconnected",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            property={"isLow"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="battery_is_low",
            device_class=BinarySensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            property={"lowFluid"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="battery_low_fluid",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            property={"overheating"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="battery_overheating",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            property={"rechargeable"},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="battery_rechargeable",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.BATTERY,
                CommandClass.SENSOR_ALARM,
            },
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(key="boolean"),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    # When CC is Sensor Binary and device class generic is Binary Sensor, entity should
    # be enabled by default
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        device_class_generic={"Binary Sensor"},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_BINARY},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(key="sensor_binary"),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    # Legacy binary sensors are phased out (replaced by notification sensors)
    # Disable by default to not confuse users
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_BINARY},
            type={ValueType.BOOLEAN},
        ),
        entity_description=BinarySensorEntityDescription(
            key="sensor_binary_legacy",
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.INDICATOR},
            type={ValueType.BOOLEAN},
            readable=True,
            writeable=False,
        ),
        entity_description=BinarySensorEntityDescription(
            key="indicator",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveBooleanBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.LOCK, CommandClass.DOOR_LOCK},
            property={DOOR_STATUS_PROPERTY},
            type={ValueType.ANY},
        ),
        entity_description=PropertyZWaveJSEntityDescription(
            key=DOOR_STATUS_PROPERTY,
            on_states=("open",),
            device_class=BinarySensorDeviceClass.DOOR,
        ),
        entity_class=ZWavePropertyBinarySensor,
    ),
    # Notification sensors
    # https://github.com/zwave-js/specs/blob/master/Registries/Notification%20Command%20Class%2C%20list%20of%20assigned%20Notifications.xlsx
    #
    # Rules:
    # A catch-all schema for the remaining states of a notification type should
    # not have a device class and should be marked as diagnostic. Exceptions,
    # commented on the schema, keep existing entities in place: the Home
    # Security, System, Emergency and Siren catch-alls and the generic catch-all
    # for notification types without own schemas are not diagnostic.
    # The Access Control schemas are further up in this list.
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_states_keys={
                SmokeAlarmNotificationEvent.SENSOR_STATUS_SMOKE_DETECTED_LOCATION_PROVIDED,
                SmokeAlarmNotificationEvent.SENSOR_STATUS_SMOKE_DETECTED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SMOKE_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 1: Smoke Alarm - State Id's 1 and 2 - Smoke detected
            key=NOTIFICATION_SMOKE_ALARM,
            states={
                SmokeAlarmNotificationEvent.SENSOR_STATUS_SMOKE_DETECTED_LOCATION_PROVIDED,
                SmokeAlarmNotificationEvent.SENSOR_STATUS_SMOKE_DETECTED,
            },
            device_class=BinarySensorDeviceClass.SMOKE,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_states_keys={
                SmokeAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                SmokeAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                SmokeAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
                SmokeAlarmNotificationEvent.DUST_IN_DEVICE_STATUS_MAINTENANCE_REQUIRED_DUST_IN_DEVICE,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SMOKE_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 1: Smoke Alarm - State Id's 4, 5, 7, 8
            key=NOTIFICATION_SMOKE_ALARM,
            states={
                SmokeAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                SmokeAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                SmokeAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
                SmokeAlarmNotificationEvent.DUST_IN_DEVICE_STATUS_MAINTENANCE_REQUIRED_DUST_IN_DEVICE,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SMOKE_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 1: Smoke Alarm - All other State Id's
            key=NOTIFICATION_SMOKE_ALARM,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                0,
                SmokeAlarmNotificationEvent.SENSOR_STATUS_SMOKE_DETECTED_LOCATION_PROVIDED,
                SmokeAlarmNotificationEvent.SENSOR_STATUS_SMOKE_DETECTED,
                SmokeAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                SmokeAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                SmokeAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
                SmokeAlarmNotificationEvent.DUST_IN_DEVICE_STATUS_MAINTENANCE_REQUIRED_DUST_IN_DEVICE,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 8: Power Management - State Id 3 (Mains re-connected),
            # with State Id 2 (Mains disconnected) as its off state
            key=NOTIFICATION_POWER_MANAGEMENT,
            not_states={
                PowerManagementNotificationEvent.IDLE,
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_DISCONNECTED,
            },
            states={
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED
            },
            device_class=BinarySensorDeviceClass.PLUG,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=DEPRECATED_MAINS_DISCONNECTED_DESCRIPTION,
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_DISCONNECTED
            },
            not_available_states_keys={
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 8: Power Management - State Id 2 (Mains disconnected)
            # without State Id 3, so there is no PLUG sensor to replace it
            key=NOTIFICATION_POWER_MANAGEMENT,
            states={
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_DISCONNECTED
            },
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                PowerManagementNotificationEvent.OVER_CURRENT_STATUS_OVER_CURRENT_DETECTED,
                PowerManagementNotificationEvent.OVER_VOLTAGE_STATUS_OVER_VOLTAGE_DETECTED,
                PowerManagementNotificationEvent.OVER_LOAD_STATUS_OVER_LOAD_DETECTED,
                PowerManagementNotificationEvent.LOAD_ERROR,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 8: Power Management - State Id's 6, 7, 8, 9 (power status)
            key=NOTIFICATION_POWER_MANAGEMENT,
            states={
                PowerManagementNotificationEvent.OVER_CURRENT_STATUS_OVER_CURRENT_DETECTED,
                PowerManagementNotificationEvent.OVER_VOLTAGE_STATUS_OVER_VOLTAGE_DETECTED,
                PowerManagementNotificationEvent.OVER_LOAD_STATUS_OVER_LOAD_DETECTED,
                PowerManagementNotificationEvent.LOAD_ERROR,
            },
            device_class=BinarySensorDeviceClass.SAFETY,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_REPLACE_BATTERY_SOON,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_REPLACE_BATTERY_NOW,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_BATTERY_FLUID_IS_LOW,
                PowerManagementNotificationEvent.BATTERY_LEVEL_STATUS_CHARGE_BATTERY_SOON,
                PowerManagementNotificationEvent.BATTERY_LEVEL_STATUS_CHARGE_BATTERY_NOW,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 8: Power Management -
            # State Id's 10, 11, 17 (battery maintenance), 14, 15 (battery level)
            key=NOTIFICATION_POWER_MANAGEMENT,
            states={
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_REPLACE_BATTERY_SOON,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_REPLACE_BATTERY_NOW,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_BATTERY_FLUID_IS_LOW,
                PowerManagementNotificationEvent.BATTERY_LEVEL_STATUS_CHARGE_BATTERY_SOON,
                PowerManagementNotificationEvent.BATTERY_LEVEL_STATUS_CHARGE_BATTERY_NOW,
            },
            device_class=BinarySensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                PowerManagementNotificationEvent.BATTERY_LOAD_STATUS_BATTERY_IS_CHARGING
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 8: Power Management - State Id 12 (Battery is charging)
            key=NOTIFICATION_POWER_MANAGEMENT,
            states={
                PowerManagementNotificationEvent.BATTERY_LOAD_STATUS_BATTERY_IS_CHARGING
            },
            device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.POWER_MANAGEMENT)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 8: Power Management - All other State Id's
            key=NOTIFICATION_POWER_MANAGEMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                PowerManagementNotificationEvent.IDLE,
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_DISCONNECTED,
                PowerManagementNotificationEvent.MAINS_STATUS_AC_MAINS_RE_CONNECTED,
                PowerManagementNotificationEvent.OVER_CURRENT_STATUS_OVER_CURRENT_DETECTED,
                PowerManagementNotificationEvent.OVER_VOLTAGE_STATUS_OVER_VOLTAGE_DETECTED,
                PowerManagementNotificationEvent.OVER_LOAD_STATUS_OVER_LOAD_DETECTED,
                PowerManagementNotificationEvent.LOAD_ERROR,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_REPLACE_BATTERY_SOON,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_REPLACE_BATTERY_NOW,
                PowerManagementNotificationEvent.BATTERY_MAINTENANCE_STATUS_BATTERY_FLUID_IS_LOW,
                PowerManagementNotificationEvent.BATTERY_LEVEL_STATUS_CHARGE_BATTERY_SOON,
                PowerManagementNotificationEvent.BATTERY_LEVEL_STATUS_CHARGE_BATTERY_NOW,
                PowerManagementNotificationEvent.BATTERY_LOAD_STATUS_BATTERY_IS_CHARGING,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_states_keys={
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HEAT_ALARM)
            },
        ),
        device_class_generic=HEAT_PRIMARY_DEVICE_CLASSES,
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 4: Heat - overheat/underheat detected (primary)
            key=NOTIFICATION_HEAT,
            states={
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED,
            },
            device_class=BinarySensorDeviceClass.HEAT,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_states_keys={
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HEAT_ALARM)
            },
        ),
        not_device_class_generic=HEAT_PRIMARY_DEVICE_CLASSES,
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 4: Heat - overheat/underheat detected (diagnostic)
            key=NOTIFICATION_HEAT,
            states={
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED,
            },
            device_class=BinarySensorDeviceClass.HEAT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_states_keys={
                HeatAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                HeatAlarmNotificationEvent.DUST_IN_DEVICE_STATUS_MAINTENANCE_REQUIRED_DUST_IN_DEVICE,
                HeatAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HEAT_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 4: Heat - replacement/dust/inspection
            key=NOTIFICATION_HEAT,
            states={
                HeatAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                HeatAlarmNotificationEvent.DUST_IN_DEVICE_STATUS_MAINTENANCE_REQUIRED_DUST_IN_DEVICE,
                HeatAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={
                CommandClass.NOTIFICATION,
            },
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HEAT_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 4: Heat - All other State Id's
            # Rapid rise and fall are events, and not states.
            key=NOTIFICATION_HEAT,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                HeatAlarmNotificationEvent.IDLE,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_OVERHEAT_DETECTED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED_LOCATION_PROVIDED,
                HeatAlarmNotificationEvent.HEAT_SENSOR_STATUS_UNDERHEAT_DETECTED,
                HeatAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                HeatAlarmNotificationEvent.DUST_IN_DEVICE_STATUS_MAINTENANCE_REQUIRED_DUST_IN_DEVICE,
                HeatAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Water Valve"},
            property_key={WATER_VALVE_VALVE_OPERATION_PROPERTY_KEY},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_VALVE)
            },
        ),
        allow_multi=True,
        entity_description=KnownStateNotificationZWaveJSEntityDescription(
            # NotificationType 15: Water Valve - valve operation
            key=NOTIFICATION_WATER_VALVE,
            name="Valve",
            device_class=BinarySensorDeviceClass.OPENING,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Water Valve"},
            property_key={WATER_VALVE_MASTER_VALVE_OPERATION_PROPERTY_KEY},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_VALVE)
            },
        ),
        allow_multi=True,
        entity_description=KnownStateNotificationZWaveJSEntityDescription(
            # NotificationType 15: Water Valve - master valve operation
            key=NOTIFICATION_WATER_VALVE,
            name="Main valve",
            device_class=BinarySensorDeviceClass.OPENING,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Water Valve"},
            property_key=WATER_VALVE_PROBLEM_PROPERTY_KEYS,
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_VALVE)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 15: Water Valve - short circuit, current alarm, jammed
            key=NOTIFICATION_WATER_VALVE,
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"Water Valve"},
            not_property_key=WATER_VALVE_OPERATION_PROPERTY_KEYS
            | WATER_VALVE_PROBLEM_PROPERTY_KEYS,
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_VALVE)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 15: Water Valve - All other notification values
            key=NOTIFICATION_WATER_VALVE,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                CoAlarmNotificationEvent.SENSOR_STATUS_CARBON_MONOXIDE_DETECTED_LOCATION_PROVIDED,
                CoAlarmNotificationEvent.SENSOR_STATUS_CARBON_MONOXIDE_DETECTED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.CO_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 2: Carbon Monoxide - State Id's 1 and 2
            key=NOTIFICATION_CARBON_MONOOXIDE,
            states={
                CoAlarmNotificationEvent.SENSOR_STATUS_CARBON_MONOXIDE_DETECTED_LOCATION_PROVIDED,
                CoAlarmNotificationEvent.SENSOR_STATUS_CARBON_MONOXIDE_DETECTED,
            },
            device_class=BinarySensorDeviceClass.CO,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                CoAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                CoAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                CoAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.CO_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 2: Carbon Monoxide - State Id's 4, 5, 7
            key=NOTIFICATION_CARBON_MONOOXIDE,
            states={
                CoAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                CoAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                CoAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.CO_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 2: Carbon Monoxide - All other State Id's
            key=NOTIFICATION_CARBON_MONOOXIDE,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                CoAlarmNotificationEvent.IDLE,
                CoAlarmNotificationEvent.SENSOR_STATUS_CARBON_MONOXIDE_DETECTED_LOCATION_PROVIDED,
                CoAlarmNotificationEvent.SENSOR_STATUS_CARBON_MONOXIDE_DETECTED,
                CoAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                CoAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                CoAlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                Co2AlarmNotificationEvent.SENSOR_STATUS_CARBON_DIOXIDE_DETECTED_LOCATION_PROVIDED,
                Co2AlarmNotificationEvent.SENSOR_STATUS_CARBON_DIOXIDE_DETECTED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.CO2_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 3: Carbon Dioxide - State Id's 1 and 2
            key=NOTIFICATION_CARBON_DIOXIDE,
            states={
                Co2AlarmNotificationEvent.SENSOR_STATUS_CARBON_DIOXIDE_DETECTED_LOCATION_PROVIDED,
                Co2AlarmNotificationEvent.SENSOR_STATUS_CARBON_DIOXIDE_DETECTED,
            },
            device_class=BinarySensorDeviceClass.GAS,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                Co2AlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                Co2AlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                Co2AlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.CO2_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 3: Carbon Dioxide - State Id's 4, 5, 7
            key=NOTIFICATION_CARBON_DIOXIDE,
            states={
                Co2AlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                Co2AlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                Co2AlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.CO2_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 3: Carbon Dioxide - All other State Id's
            key=NOTIFICATION_CARBON_DIOXIDE,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                Co2AlarmNotificationEvent.IDLE,
                Co2AlarmNotificationEvent.SENSOR_STATUS_CARBON_DIOXIDE_DETECTED_LOCATION_PROVIDED,
                Co2AlarmNotificationEvent.SENSOR_STATUS_CARBON_DIOXIDE_DETECTED,
                Co2AlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
                Co2AlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED_END_OF_LIFE,
                Co2AlarmNotificationEvent.PERIODIC_INSPECTION_STATUS_MAINTENANCE_REQUIRED_PLANNED_PERIODIC_INSPECTION,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                GasAlarmNotificationEvent.COMBUSTIBLE_GAS_STATUS_COMBUSTIBLE_GAS_DETECTED_LOCATION_PROVIDED,
                GasAlarmNotificationEvent.COMBUSTIBLE_GAS_STATUS_COMBUSTIBLE_GAS_DETECTED,
                GasAlarmNotificationEvent.TOXIC_GAS_STATUS_TOXIC_GAS_DETECTED_LOCATION_PROVIDED,
                GasAlarmNotificationEvent.TOXIC_GAS_STATUS_TOXIC_GAS_DETECTED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.GAS_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 18: Gas - State Id's 1, 2, 3, 4
            key=NOTIFICATION_GAS,
            states={
                GasAlarmNotificationEvent.COMBUSTIBLE_GAS_STATUS_COMBUSTIBLE_GAS_DETECTED_LOCATION_PROVIDED,
                GasAlarmNotificationEvent.COMBUSTIBLE_GAS_STATUS_COMBUSTIBLE_GAS_DETECTED,
                GasAlarmNotificationEvent.TOXIC_GAS_STATUS_TOXIC_GAS_DETECTED_LOCATION_PROVIDED,
                GasAlarmNotificationEvent.TOXIC_GAS_STATUS_TOXIC_GAS_DETECTED,
            },
            device_class=BinarySensorDeviceClass.GAS,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                GasAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.GAS_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 18: Gas - State Id 6
            key=NOTIFICATION_GAS,
            states={
                GasAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.GAS_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 18: Gas - All other State Id's
            key=NOTIFICATION_GAS,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                GasAlarmNotificationEvent.IDLE,
                GasAlarmNotificationEvent.COMBUSTIBLE_GAS_STATUS_COMBUSTIBLE_GAS_DETECTED_LOCATION_PROVIDED,
                GasAlarmNotificationEvent.COMBUSTIBLE_GAS_STATUS_COMBUSTIBLE_GAS_DETECTED,
                GasAlarmNotificationEvent.TOXIC_GAS_STATUS_TOXIC_GAS_DETECTED_LOCATION_PROVIDED,
                GasAlarmNotificationEvent.TOXIC_GAS_STATUS_TOXIC_GAS_DETECTED,
                GasAlarmNotificationEvent.MAINTENANCE_STATUS_REPLACEMENT_REQUIRED,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                WaterAlarmNotificationEvent.SENSOR_STATUS_WATER_LEAK_DETECTED_LOCATION_PROVIDED,
                WaterAlarmNotificationEvent.SENSOR_STATUS_WATER_LEAK_DETECTED,
                WaterAlarmNotificationEvent.WATER_LEVEL_DROPPED_LOCATION_PROVIDED,
                WaterAlarmNotificationEvent.WATER_LEVEL_DROPPED,
                WaterAlarmNotificationEvent.WATER_FLOW_ALARM,
                WaterAlarmNotificationEvent.WATER_PRESSURE_ALARM,
                WaterAlarmNotificationEvent.WATER_TEMPERATURE_ALARM,
                WaterAlarmNotificationEvent.WATER_LEVEL_ALARM,
                WaterAlarmNotificationEvent.PUMP_STATUS_SUMP_PUMP_ACTIVE,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 5: Water - State Id's 1, 2, 3, 4, 6, 7, 8, 9, 0A
            key=NOTIFICATION_WATER,
            states={
                WaterAlarmNotificationEvent.SENSOR_STATUS_WATER_LEAK_DETECTED_LOCATION_PROVIDED,
                WaterAlarmNotificationEvent.SENSOR_STATUS_WATER_LEAK_DETECTED,
                WaterAlarmNotificationEvent.WATER_LEVEL_DROPPED_LOCATION_PROVIDED,
                WaterAlarmNotificationEvent.WATER_LEVEL_DROPPED,
                WaterAlarmNotificationEvent.WATER_FLOW_ALARM,
                WaterAlarmNotificationEvent.WATER_PRESSURE_ALARM,
                WaterAlarmNotificationEvent.WATER_TEMPERATURE_ALARM,
                WaterAlarmNotificationEvent.WATER_LEVEL_ALARM,
                WaterAlarmNotificationEvent.PUMP_STATUS_SUMP_PUMP_ACTIVE,
            },
            device_class=BinarySensorDeviceClass.MOISTURE,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                WaterAlarmNotificationEvent.PUMP_STATUS_SUMP_PUMP_FAILURE,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 5: Water - State Id's B
            key=NOTIFICATION_WATER,
            states={
                WaterAlarmNotificationEvent.PUMP_STATUS_SUMP_PUMP_FAILURE,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.WATER_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 5: Water - All other State Id's
            key=NOTIFICATION_WATER,
            entity_category=EntityCategory.DIAGNOSTIC,
            not_states={
                WaterAlarmNotificationEvent.IDLE,
                WaterAlarmNotificationEvent.SENSOR_STATUS_WATER_LEAK_DETECTED_LOCATION_PROVIDED,
                WaterAlarmNotificationEvent.SENSOR_STATUS_WATER_LEAK_DETECTED,
                WaterAlarmNotificationEvent.WATER_LEVEL_DROPPED_LOCATION_PROVIDED,
                WaterAlarmNotificationEvent.WATER_LEVEL_DROPPED,
                WaterAlarmNotificationEvent.WATER_FLOW_ALARM,
                WaterAlarmNotificationEvent.WATER_PRESSURE_ALARM,
                WaterAlarmNotificationEvent.WATER_TEMPERATURE_ALARM,
                WaterAlarmNotificationEvent.WATER_LEVEL_ALARM,
                WaterAlarmNotificationEvent.PUMP_STATUS_SUMP_PUMP_ACTIVE,
                WaterAlarmNotificationEvent.PUMP_STATUS_SUMP_PUMP_FAILURE,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                HomeSecurityNotificationEvent.SENSOR_STATUS_INTRUSION_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.SENSOR_STATUS_INTRUSION,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HOME_SECURITY)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 7: Home Security - State Id's 1, 2 (intrusion)
            key=NOTIFICATION_HOME_SECURITY,
            states={
                HomeSecurityNotificationEvent.SENSOR_STATUS_INTRUSION_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.SENSOR_STATUS_INTRUSION,
            },
            device_class=BinarySensorDeviceClass.SAFETY,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                HomeSecurityNotificationEvent.COVER_STATUS_TAMPERING_PRODUCT_COVER_REMOVED,
                HomeSecurityNotificationEvent.TAMPERING_INVALID_CODE,
                HomeSecurityNotificationEvent.TAMPERING_PRODUCT_MOVED,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HOME_SECURITY)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 7: Home Security - State Id's 3, 4, 9 (tampering)
            key=NOTIFICATION_HOME_SECURITY,
            states={
                HomeSecurityNotificationEvent.COVER_STATUS_TAMPERING_PRODUCT_COVER_REMOVED,
                HomeSecurityNotificationEvent.TAMPERING_INVALID_CODE,
                HomeSecurityNotificationEvent.TAMPERING_PRODUCT_MOVED,
            },
            device_class=BinarySensorDeviceClass.TAMPER,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                HomeSecurityNotificationEvent.GLASS_BREAKAGE_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.GLASS_BREAKAGE,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HOME_SECURITY)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 7: Home Security - State Id's 5, 6 (glass breakage)
            key=NOTIFICATION_HOME_SECURITY,
            states={
                HomeSecurityNotificationEvent.GLASS_BREAKAGE_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.GLASS_BREAKAGE,
            },
            device_class=BinarySensorDeviceClass.GLASS_BREAK,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                HomeSecurityNotificationEvent.MOTION_SENSOR_STATUS_MOTION_DETECTION_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.MOTION_SENSOR_STATUS_MOTION_DETECTION,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HOME_SECURITY)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 7: Home Security - State Id's 7, 8 (motion)
            key=NOTIFICATION_HOME_SECURITY,
            states={
                HomeSecurityNotificationEvent.MOTION_SENSOR_STATUS_MOTION_DETECTION_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.MOTION_SENSOR_STATUS_MOTION_DETECTION,
            },
            device_class=BinarySensorDeviceClass.MOTION,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.HOME_SECURITY)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 7: Home Security - All other State Id's
            # Not diagnostic, unlike other catch-alls, to not move existing entities.
            key=NOTIFICATION_HOME_SECURITY,
            not_states={
                HomeSecurityNotificationEvent.IDLE,
                HomeSecurityNotificationEvent.SENSOR_STATUS_INTRUSION_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.SENSOR_STATUS_INTRUSION,
                HomeSecurityNotificationEvent.COVER_STATUS_TAMPERING_PRODUCT_COVER_REMOVED,
                HomeSecurityNotificationEvent.TAMPERING_INVALID_CODE,
                HomeSecurityNotificationEvent.TAMPERING_PRODUCT_MOVED,
                HomeSecurityNotificationEvent.GLASS_BREAKAGE_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.GLASS_BREAKAGE,
                HomeSecurityNotificationEvent.MOTION_SENSOR_STATUS_MOTION_DETECTION_LOCATION_PROVIDED,
                HomeSecurityNotificationEvent.MOTION_SENSOR_STATUS_MOTION_DETECTION,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                SystemNotificationEvent.HARDWARE_STATUS_SYSTEM_HARDWARE_FAILURE,
                SystemNotificationEvent.SOFTWARE_STATUS_SYSTEM_SOFTWARE_FAILURE,
                SystemNotificationEvent.HARDWARE_STATUS_SYSTEM_HARDWARE_FAILURE_WITH_FAILURE_CODE,
                SystemNotificationEvent.SOFTWARE_STATUS_SYSTEM_SOFTWARE_FAILURE_WITH_FAILURE_CODE,
                SystemNotificationEvent.COVER_STATUS_TAMPERING_PRODUCT_COVER_REMOVED,
                SystemNotificationEvent.EMERGENCY_SHUTOFF,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SYSTEM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 9: System - State Id's 1, 2, 3, 4, 6, 7
            key=NOTIFICATION_SYSTEM,
            states={
                SystemNotificationEvent.HARDWARE_STATUS_SYSTEM_HARDWARE_FAILURE,
                SystemNotificationEvent.SOFTWARE_STATUS_SYSTEM_SOFTWARE_FAILURE,
                SystemNotificationEvent.HARDWARE_STATUS_SYSTEM_HARDWARE_FAILURE_WITH_FAILURE_CODE,
                SystemNotificationEvent.SOFTWARE_STATUS_SYSTEM_SOFTWARE_FAILURE_WITH_FAILURE_CODE,
                SystemNotificationEvent.COVER_STATUS_TAMPERING_PRODUCT_COVER_REMOVED,
                SystemNotificationEvent.EMERGENCY_SHUTOFF,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SYSTEM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 9: System - All other State Id's
            # Not diagnostic, unlike other catch-alls, to not move existing entities.
            key=NOTIFICATION_SYSTEM,
            not_states={
                SystemNotificationEvent.IDLE,
                SystemNotificationEvent.HARDWARE_STATUS_SYSTEM_HARDWARE_FAILURE,
                SystemNotificationEvent.SOFTWARE_STATUS_SYSTEM_SOFTWARE_FAILURE,
                SystemNotificationEvent.HARDWARE_STATUS_SYSTEM_HARDWARE_FAILURE_WITH_FAILURE_CODE,
                SystemNotificationEvent.SOFTWARE_STATUS_SYSTEM_SOFTWARE_FAILURE_WITH_FAILURE_CODE,
                SystemNotificationEvent.COVER_STATUS_TAMPERING_PRODUCT_COVER_REMOVED,
                SystemNotificationEvent.EMERGENCY_SHUTOFF,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                EmergencyAlarmNotificationEvent.CONTACT_POLICE,
                EmergencyAlarmNotificationEvent.CONTACT_FIRE_SERVICE,
                EmergencyAlarmNotificationEvent.CONTACT_MEDICAL_SERVICE,
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.EMERGENCY_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 10: Emergency - State Id's 1, 2, 3
            key=NOTIFICATION_EMERGENCY,
            states={
                EmergencyAlarmNotificationEvent.CONTACT_POLICE,
                EmergencyAlarmNotificationEvent.CONTACT_FIRE_SERVICE,
                EmergencyAlarmNotificationEvent.CONTACT_MEDICAL_SERVICE,
            },
            device_class=BinarySensorDeviceClass.PROBLEM,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.EMERGENCY_ALARM)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 10: Emergency - All other State Id's
            # Not diagnostic, unlike other catch-alls, to not move existing entities.
            key=NOTIFICATION_EMERGENCY,
            not_states={
                EmergencyAlarmNotificationEvent.IDLE,
                EmergencyAlarmNotificationEvent.CONTACT_POLICE,
                EmergencyAlarmNotificationEvent.CONTACT_FIRE_SERVICE,
                EmergencyAlarmNotificationEvent.CONTACT_MEDICAL_SERVICE,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states_keys={
                SirenNotificationEvent.SIREN_STATUS_SIREN_ACTIVE
            },
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SIREN)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 14: Siren - State Id 1
            key=NOTIFICATION_SIREN,
            states={SirenNotificationEvent.SIREN_STATUS_SIREN_ACTIVE},
            device_class=BinarySensorDeviceClass.SOUND,
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, NotificationType.SIREN)
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # NotificationType 14: Siren - All other State Id's
            # Not diagnostic, unlike other catch-alls, to not move existing entities.
            key=NOTIFICATION_SIREN,
            not_states={
                SirenNotificationEvent.IDLE,
                SirenNotificationEvent.SIREN_STATUS_SIREN_ACTIVE,
            },
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            # Every notification type without own schemas.
            not_any_available_cc_specific={
                (CC_SPECIFIC_NOTIFICATION_TYPE, notification_type)
                for notification_type in (
                    NotificationType.SMOKE_ALARM,
                    NotificationType.CO_ALARM,
                    NotificationType.CO2_ALARM,
                    NotificationType.HEAT_ALARM,
                    NotificationType.WATER_ALARM,
                    NotificationType.ACCESS_CONTROL,
                    NotificationType.HOME_SECURITY,
                    NotificationType.POWER_MANAGEMENT,
                    NotificationType.SYSTEM,
                    NotificationType.EMERGENCY_ALARM,
                    NotificationType.SIREN,
                    NotificationType.WATER_VALVE,
                    NotificationType.GAS_ALARM,
                )
            },
        ),
        allow_multi=True,
        entity_description=NotificationZWaveJSEntityDescription(
            # Notification types without own schemas - All State Id's except idle
            # Not diagnostic, unlike other catch-alls, to not move existing entities.
            key="notification",
        ),
        entity_class=ZWaveNotificationBinarySensor,
    ),
    # Configuration CC parameters
    NewZWaveDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        primary_value=CONFIG_PARAMETER_READABLE_VALUE_SCHEMA,
        primary_value_filter=_is_read_only_boolean_config_parameter,
        entity_description=BinarySensorEntityDescription(
            key="config_parameter",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveConfigParameterBinarySensor,
    ),
]
