"""Support for LaCrosse sensor components."""

from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Any, override

import probatio
import pylacrosse

from homeassistant.components.sensor import (
    ENTITY_ID_FORMAT,
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config import config_per_platform
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_DEVICE,
    CONF_ID,
    CONF_NAME,
    CONF_SENSORS,
    CONF_TYPE,
    PERCENTAGE,
    UnitOfTemperature,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType, Undefined
from homeassistant.util.hass_dict import HassKey

from . import LaCrosseConfigEntry
from .const import (
    CONF_BAUD,
    CONF_DATARATE,
    CONF_EXPIRE_AFTER,
    CONF_FREQUENCY,
    CONF_JEELINK_LED,
    CONF_LEGACY_CONFIGURED_TYPES,
    CONF_LEGACY_ENTITY_KEYS,
    CONF_SENSOR_NAME,
    CONF_TOGGLE_INTERVAL,
    CONF_TOGGLE_MASK,
    DEFAULT_BAUD,
    DEFAULT_DEVICE,
    DOMAIN,
    SIGNAL_READING,
    sensor_device_key,
)

TYPES = ["battery", "humidity", "temperature"]

SENSOR_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ID): cv.positive_int,
        probatio.Optional(CONF_EXPIRE_AFTER): cv.positive_int,
        probatio.Required(CONF_TYPE): probatio.In(TYPES),
        probatio.Optional(CONF_NAME): cv.string,
    }
)

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_SENSORS): cv.schema_with_slug_keys(SENSOR_SCHEMA),
        probatio.Optional(CONF_BAUD, default=DEFAULT_BAUD): cv.positive_int,
        probatio.Optional(CONF_DATARATE): cv.positive_int,
        probatio.Optional(CONF_DEVICE): cv.string,
        probatio.Optional(CONF_FREQUENCY): cv.positive_int,
        probatio.Optional(CONF_JEELINK_LED): cv.boolean,
        probatio.Optional(CONF_TOGGLE_INTERVAL): cv.positive_int,
        probatio.Optional(CONF_TOGGLE_MASK): cv.positive_int,
    }
)

IMPORTS: HassKey[ImportBatch] = HassKey(f"{DOMAIN}_imports")


class ImportBatch:
    """Coordinate the configured entities in a YAML import batch."""

    def __init__(self, hass: HomeAssistant, configs: list[ConfigType]) -> None:
        """Track the configured entity IDs and pending imports."""
        self.hass = hass
        self.pending_imports = configs
        self.reserved_ids = {
            async_generate_entity_id(ENTITY_ID_FORMAT, key, current_ids=())
            for config in configs
            for key in config[CONF_SENSORS]
        }
        self.pending_entities: dict[
            str, tuple[AddConfigEntryEntitiesCallback, list[LaCrosseSensor]]
        ] = {}
        self.allocated_ids: dict[str, str] = {}

    @callback
    def async_add(
        self,
        entry: LaCrosseConfigEntry,
        add_entities: AddConfigEntryEntitiesCallback,
        entities: list[LaCrosseSensor],
    ) -> None:
        """Add generated entities after the initial YAML imports."""
        if not entities:
            return
        entry.async_on_unload(partial(self.async_cancel, entry.entry_id))
        if self.pending_imports:
            self.pending_entities[entry.entry_id] = (add_entities, entities)
            return
        self._async_add_entities(entry.entry_id, add_entities, entities)

    @callback
    def async_cancel(self, entry_id: str) -> None:
        """Cancel pending entities and release their proposed IDs."""
        self.pending_entities.pop(entry_id, None)
        self.allocated_ids = {
            entity_id: owner
            for entity_id, owner in self.allocated_ids.items()
            if owner != entry_id
        }

    @callback
    def async_import_finished(self, config: ConfigType) -> None:
        """Complete an import and release generated entities after the batch."""
        if config not in self.pending_imports:
            return
        self.pending_imports.remove(config)
        if self.pending_imports:
            return
        pending = self.pending_entities
        self.pending_entities = {}
        for entry_id, (add_entities, entities) in pending.items():
            self._async_add_entities(entry_id, add_entities, entities)

    @callback
    def _async_add_entities(
        self,
        entry_id: str,
        add_entities: AddConfigEntryEntitiesCallback,
        entities: list[LaCrosseSensor],
    ) -> None:
        """Protect unregistered YAML IDs when a receiver could not import."""
        registry = er.async_get(self.hass)
        reserved = {
            entity_id
            for entity_id in self.reserved_ids
            if not registry.async_is_registered(entity_id)
        }
        if reserved:
            self.allocated_ids = {
                entity_id: owner
                for entity_id, owner in self.allocated_ids.items()
                if not registry.async_is_registered(entity_id)
            }
            device_registry = dr.async_get(self.hass)
            for entity in entities:
                unique_id = entity.unique_id
                if TYPE_CHECKING:
                    assert unique_id is not None
                if registry.async_get_entity_id("sensor", DOMAIN, unique_id):
                    continue
                device = device_registry.async_get_device_by_identifier(
                    entity.device_identifier, entry_id
                )
                name = (device.name_by_user or device.name) if device else None
                name = name or entity.id_hint_name
                entity.entity_id = registry.async_get_available_entity_id(
                    "sensor",
                    f"{name} {entity.entity_description.key}",
                    reserved_entity_ids=reserved | self.allocated_ids.keys(),
                )
                self.allocated_ids[entity.entity_id] = entry_id
        add_entities(entities)


@callback
def async_prepare_imports(hass: HomeAssistant, config: ConfigType) -> None:
    """Collect valid YAML receiver configurations before they are imported."""
    configs = []
    for platform, platform_config in config_per_platform(config, "sensor"):
        if platform != DOMAIN:
            continue
        try:
            configs.append(PLATFORM_SCHEMA(platform_config))
        except probatio.Invalid:
            continue
    hass.data[IMPORTS] = ImportBatch(hass, configs)


def sensor_entity_key(
    sensor_key: str,
    sensor_type: str,
) -> str:
    """Return the entity key for a sensor type."""
    return f"{sensor_key}_{sensor_type}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LaCrosseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LaCrosse sensors from a config entry."""
    legacy_entities: list[LaCrosseSensor] = []
    new_entities: list[LaCrosseSensor] = []
    disabled_entities: list[LaCrosseSensor] = []
    for sensor_key, sensor_config in entry.data[CONF_SENSORS].items():
        device_name = sensor_config.get(CONF_SENSOR_NAME)
        legacy_entity_keys = sensor_config.get(CONF_LEGACY_ENTITY_KEYS, {})
        legacy_configured_types = sensor_config.get(CONF_LEGACY_CONFIGURED_TYPES)
        for description, sensor_class in SENSOR_DESCRIPTIONS:
            enabled_default = (
                legacy_configured_types is None
                or description.key in legacy_configured_types
            )
            if entity_keys := legacy_entity_keys.get(description.key):
                for entity_key in entity_keys:
                    sensor = sensor_class(
                        entry.entry_id,
                        sensor_key,
                        sensor_config,
                        entity_key,
                        description,
                        enabled_default,
                        device_name,
                    )
                    sensor.entity_id = async_generate_entity_id(
                        ENTITY_ID_FORMAT, entity_key, current_ids=()
                    )
                    legacy_entities.append(sensor)
            else:
                entity_key = sensor_entity_key(sensor_key, description.key)
                sensor = sensor_class(
                    entry.entry_id,
                    sensor_key,
                    sensor_config,
                    entity_key,
                    description,
                    enabled_default,
                    device_name,
                )
                if enabled_default:
                    new_entities.append(sensor)
                else:
                    disabled_entities.append(sensor)

    async_add_entities(legacy_entities + new_entities)
    hass.data[IMPORTS].async_add(entry, async_add_entities, disabled_entities)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the LaCrosse sensors through the legacy YAML import flow."""
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config
        )
    finally:
        hass.data[IMPORTS].async_import_finished(config)
    if result["type"] is FlowResultType.ABORT:
        if result["reason"] == "already_in_progress":
            return
        if result["reason"] != "already_configured":
            device = config.get(CONF_DEVICE, DEFAULT_DEVICE)
            async_create_issue(
                hass,
                DOMAIN,
                f"deprecated_yaml_import_issue_cannot_connect_{device}",
                breaks_in_ha_version="2027.7.0",
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=IssueSeverity.WARNING,
                translation_key="deprecated_yaml_import_issue_cannot_connect",
                translation_placeholders={
                    "device": device,
                    "integration_title": "LaCrosse",
                },
            )
            return

    async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.7.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={"domain": DOMAIN, "integration_title": "LaCrosse"},
    )


class LaCrosseSensor(SensorEntity):
    """Implementation of a Lacrosse sensor."""

    _temperature: float | None = None
    _humidity: int | None = None
    _low_battery: bool | None = None
    _new_battery: bool | None = None
    _attr_has_entity_name = True

    def __init__(
        self,
        receiver_entry_id: str,
        sensor_key: str,
        sensor_config: Mapping[str, Any],
        device_id: str,
        description: SensorEntityDescription,
        enabled_default: bool,
        device_name: str | None,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self.id_hint_name = device_name or f"LaCrosse sensor {sensor_config[CONF_ID]}"
        self._attr_entity_registry_enabled_default = enabled_default
        self._attr_unique_id = f"{receiver_entry_id}_{device_id}"
        self.device_identifier = (
            DOMAIN,
            sensor_device_key(receiver_entry_id, sensor_key),
        )
        self._attr_device_info = DeviceInfo(
            identifiers={self.device_identifier},
            manufacturer="LaCrosse",
            model=f"Sensor ID {sensor_config[CONF_ID]}",
            name=device_name if device_name is not None else Undefined,
        )

        self._signal = SIGNAL_READING.format(
            receiver_entry_id, int(sensor_config[CONF_ID])
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to readings from this receiver."""
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._signal, self._callback_lacrosse)
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "low_battery": self._low_battery,
            "new_battery": self._new_battery,
        }

    @callback
    def _callback_lacrosse(self, lacrosse_sensor: pylacrosse.LaCrosseSensor) -> None:
        """Handle a reading from the receiver."""
        self._temperature = lacrosse_sensor.temperature
        self._humidity = lacrosse_sensor.humidity
        self._low_battery = lacrosse_sensor.low_battery
        self._new_battery = lacrosse_sensor.new_battery


class LaCrosseTemperature(LaCrosseSensor):
    """Implementation of a Lacrosse temperature sensor."""

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state of the sensor."""
        return self._temperature


class LaCrosseHumidity(LaCrosseSensor):
    """Implementation of a Lacrosse humidity sensor."""

    @property
    @override
    def native_value(self) -> int | None:
        """Return the state of the sensor."""
        return self._humidity


class LaCrosseBattery(LaCrosseSensor):
    """Implementation of a Lacrosse battery sensor."""

    @property
    @override
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        if self._low_battery is None:
            return None
        if self._low_battery is True:
            return "low"
        return "ok"


SENSOR_DESCRIPTIONS: tuple[
    tuple[SensorEntityDescription, type[LaCrosseSensor]], ...
] = (
    (
        SensorEntityDescription(
            key="battery",
            device_class=SensorDeviceClass.ENUM,
            options=["low", "ok"],
            translation_key="battery",
        ),
        LaCrosseBattery,
    ),
    (
        SensorEntityDescription(
            key="humidity",
            device_class=SensorDeviceClass.HUMIDITY,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PERCENTAGE,
        ),
        LaCrosseHumidity,
    ),
    (
        SensorEntityDescription(
            key="temperature",
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        ),
        LaCrosseTemperature,
    ),
)
