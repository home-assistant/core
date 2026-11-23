"""Representation of Z-Wave sensors."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, cast, override

from zwave_js_server.const import CommandClass, RssiError
from zwave_js_server.const.command_class.energy_production import (
    CC_SPECIFIC_PARAMETER,
    CC_SPECIFIC_SCALE as ENERGY_PRODUCTION_CC_SPECIFIC_SCALE,
    EnergyProductionParameter,
    PowerScale,
)
from zwave_js_server.const.command_class.meter import (
    CC_SPECIFIC_METER_TYPE,
    CC_SPECIFIC_SCALE as METER_CC_SPECIFIC_SCALE,
    RESET_METER_OPTION_TARGET_VALUE,
    RESET_METER_OPTION_TYPE,
    VALUE_PROPERTY,
    ElectricScale,
    GasScale,
    MeterType,
    WaterScale,
)
from zwave_js_server.const.command_class.multilevel_sensor import (
    CC_SPECIFIC_SCALE as MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
    CC_SPECIFIC_SENSOR_TYPE,
    HUMIDITY_SENSORS,
    ILLUMINANCE_SENSORS,
    SIGNAL_STRENGTH_SENSORS,
    TEMPERATURE_SENSORS,
    AirPressureScale,
    BloodPressureScale,
    CarbonDioxideLevelScale,
    CarbonMonoxideLevelScale,
    CurrentScale,
    HumidityScale,
    IlluminanceScale,
    MultilevelSensorType,
    PowerScale as MultilevelSensorPowerScale,
    PressureScale,
    RfSignalStrengthScale,
    TemperatureScale,
    UltravioletScale,
    VoltageScale,
    WaterOxidationReductionPotentialScale,
)
from zwave_js_server.exceptions import (
    BaseZwaveJSServerError,
    RssiErrorReceived,
    UnknownValueData,
)
from zwave_js_server.model.controller import Controller
from zwave_js_server.model.controller.statistics import ControllerStatistics
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.node import Node as ZwaveNode
from zwave_js_server.model.node.statistics import NodeStatistics
from zwave_js_server.model.value import Value as ZwaveValue
from zwave_js_server.util.command_class.energy_production import (
    get_energy_production_scale_type,
)
from zwave_js_server.util.command_class.meter import (
    get_meter_scale_type,
    get_meter_type,
)
from zwave_js_server.util.command_class.multilevel_sensor import (
    get_multilevel_sensor_scale_type,
)

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UV_INDEX,
    EntityCategory,
    Platform,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType, Undefined

from .binary_sensor import is_valid_notification_binary_sensor
from .const import (
    ATTR_METER_TYPE,
    ATTR_METER_TYPE_NAME,
    ATTR_VALUE,
    DOMAIN,
    ENTITY_DESC_KEY_BATTERY_LIST_STATE,
    ENTITY_DESC_KEY_BATTERY_MAXIMUM_CAPACITY,
    ENTITY_DESC_KEY_BATTERY_TEMPERATURE,
    ENTITY_DESC_KEY_CO,
    ENTITY_DESC_KEY_ENERGY_MEASUREMENT,
    ENTITY_DESC_KEY_ENERGY_PRODUCTION_TIME,
    ENTITY_DESC_KEY_ENERGY_PRODUCTION_TODAY,
    ENTITY_DESC_KEY_ENERGY_PRODUCTION_TOTAL,
    ENTITY_DESC_KEY_HUMIDITY,
    ENTITY_DESC_KEY_ILLUMINANCE,
    ENTITY_DESC_KEY_MEASUREMENT,
    ENTITY_DESC_KEY_SIGNAL_STRENGTH,
    ENTITY_DESC_KEY_TOTAL_INCREASING,
    ENTITY_DESC_KEY_UV_INDEX,
    ENTITY_DESC_KEY_VOLTAGE,
    EVENT_METADATA_UPDATED,
    LOGGER,
)
from .discovery_data_template import (
    NumericSensorDataTemplate,
    NumericSensorDataTemplateData,
)
from .entity import NewZwaveDiscoveryInfo, ZWaveBaseEntity, ZWaveNodeBaseEntity
from .helpers import get_device_id
from .migrate import async_migrate_statistics_sensors
from .models import (
    NewZWaveDiscoverySchema,
    ValueType,
    ZwaveDiscoveryInfo,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0


# These descriptions should have a non None unit of measurement.
ENTITY_DESCRIPTION_KEY_UNIT_MAP: dict[tuple[str, str], SensorEntityDescription] = {
    (
        ENTITY_DESC_KEY_BATTERY_MAXIMUM_CAPACITY,
        UnitOfRatio.PERCENTAGE,
    ): SensorEntityDescription(
        key=ENTITY_DESC_KEY_BATTERY_MAXIMUM_CAPACITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        entity_registry_enabled_default=False,
    ),
    (
        ENTITY_DESC_KEY_BATTERY_TEMPERATURE,
        UnitOfTemperature.CELSIUS,
    ): SensorEntityDescription(
        key=ENTITY_DESC_KEY_BATTERY_TEMPERATURE,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_registry_enabled_default=False,
    ),
    (
        ENTITY_DESC_KEY_ENERGY_PRODUCTION_TIME,
        UnitOfTime.SECONDS,
    ): SensorEntityDescription(
        key=ENTITY_DESC_KEY_ENERGY_PRODUCTION_TIME,
        name="Energy production time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
    ),
    (ENTITY_DESC_KEY_ENERGY_PRODUCTION_TIME, UnitOfTime.HOURS): SensorEntityDescription(
        key=ENTITY_DESC_KEY_ENERGY_PRODUCTION_TIME,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
    ),
    (
        ENTITY_DESC_KEY_ENERGY_PRODUCTION_TODAY,
        UnitOfEnergy.WATT_HOUR,
    ): SensorEntityDescription(
        key=ENTITY_DESC_KEY_ENERGY_PRODUCTION_TODAY,
        name="Energy production today",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
    ),
    (
        ENTITY_DESC_KEY_ENERGY_PRODUCTION_TOTAL,
        UnitOfEnergy.WATT_HOUR,
    ): SensorEntityDescription(
        key=ENTITY_DESC_KEY_ENERGY_PRODUCTION_TOTAL,
        name="Energy production total",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
    ),
}

# These descriptions are without unit of measurement.
ENTITY_DESCRIPTION_KEY_MAP = {
    ENTITY_DESC_KEY_BATTERY_LIST_STATE: SensorEntityDescription(
        key=ENTITY_DESC_KEY_BATTERY_LIST_STATE,
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    ENTITY_DESC_KEY_CO: SensorEntityDescription(
        key=ENTITY_DESC_KEY_CO,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ENTITY_DESC_KEY_ENERGY_MEASUREMENT: SensorEntityDescription(
        key=ENTITY_DESC_KEY_ENERGY_MEASUREMENT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ENTITY_DESC_KEY_HUMIDITY: SensorEntityDescription(
        key=ENTITY_DESC_KEY_HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ENTITY_DESC_KEY_ILLUMINANCE: SensorEntityDescription(
        key=ENTITY_DESC_KEY_ILLUMINANCE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ENTITY_DESC_KEY_SIGNAL_STRENGTH: SensorEntityDescription(
        key=ENTITY_DESC_KEY_SIGNAL_STRENGTH,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ENTITY_DESC_KEY_MEASUREMENT: SensorEntityDescription(
        key=ENTITY_DESC_KEY_MEASUREMENT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ENTITY_DESC_KEY_TOTAL_INCREASING: SensorEntityDescription(
        key=ENTITY_DESC_KEY_TOTAL_INCREASING,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
}


def convert_nested_attr(
    statistics: ControllerStatistics | NodeStatistics, key: str
) -> Any:
    """Convert a string that represents a nested attr to a value."""
    data = statistics
    for _key in key.split("."):
        if data is None:
            return None  # type: ignore[unreachable]
        data = getattr(data, _key)
    return data


@dataclass(frozen=True, kw_only=True)
class ZWaveJSStatisticsSensorEntityDescription(SensorEntityDescription):
    """Class to represent a Z-Wave JS statistics sensor entity description."""

    convert: Callable[[ControllerStatistics | NodeStatistics, str], Any] = getattr
    entity_registry_enabled_default: bool = False


# Controller statistics descriptions
ENTITY_DESCRIPTION_CONTROLLER_STATISTICS_LIST = [
    ZWaveJSStatisticsSensorEntityDescription(
        key="messages_tx",
        translation_key="successful_messages",
        translation_placeholders={"direction": "TX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="messages_rx",
        translation_key="successful_messages",
        translation_placeholders={"direction": "RX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="messages_dropped_tx",
        translation_key="messages_dropped",
        translation_placeholders={"direction": "TX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="messages_dropped_rx",
        translation_key="messages_dropped",
        translation_placeholders={"direction": "RX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="nak", translation_key="nak", state_class=SensorStateClass.TOTAL
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="can", translation_key="can", state_class=SensorStateClass.TOTAL
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="timeout_ack",
        translation_key="timeout_ack",
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="timeout_response",
        translation_key="timeout_response",
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="timeout_callback",
        translation_key="timeout_callback",
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_0.average",
        translation_key="avg_signal_noise",
        translation_placeholders={"channel": "0"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_0.current",
        translation_key="signal_noise",
        translation_placeholders={"channel": "0"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_1.average",
        translation_key="avg_signal_noise",
        translation_placeholders={"channel": "1"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_1.current",
        translation_key="signal_noise",
        translation_placeholders={"channel": "1"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_2.average",
        translation_key="avg_signal_noise",
        translation_placeholders={"channel": "2"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_2.current",
        translation_key="signal_noise",
        translation_placeholders={"channel": "2"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_3.average",
        translation_key="avg_signal_noise",
        translation_placeholders={"channel": "3"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        convert=convert_nested_attr,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="background_rssi.channel_3.current",
        translation_key="signal_noise",
        translation_placeholders={"channel": "3"},
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        convert=convert_nested_attr,
    ),
]

CONTROLLER_STATISTICS_KEY_MAP: dict[str, str] = {
    "messages_tx": "messagesTX",
    "messages_rx": "messagesRX",
    "messages_dropped_tx": "messagesDroppedTX",
    "messages_dropped_rx": "messagesDroppedRX",
    "nak": "NAK",
    "can": "CAN",
    "timeout_ack": "timeoutAck",
    "timeout_response": "timeoutResponse",
    "timeout_callback": "timeoutCallback",
    "background_rssi.channel_0.average": "backgroundRSSI.channel0.average",
    "background_rssi.channel_0.current": "backgroundRSSI.channel0.current",
    "background_rssi.channel_1.average": "backgroundRSSI.channel1.average",
    "background_rssi.channel_1.current": "backgroundRSSI.channel1.current",
    "background_rssi.channel_2.average": "backgroundRSSI.channel2.average",
    "background_rssi.channel_2.current": "backgroundRSSI.channel2.current",
    "background_rssi.channel_3.average": "backgroundRSSI.channel3.average",
    "background_rssi.channel_3.current": "backgroundRSSI.channel3.current",
}

# Node statistics descriptions
ENTITY_DESCRIPTION_NODE_STATISTICS_LIST = [
    ZWaveJSStatisticsSensorEntityDescription(
        key="commands_rx",
        translation_key="successful_commands",
        translation_placeholders={"direction": "RX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="commands_tx",
        translation_key="successful_commands",
        translation_placeholders={"direction": "TX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="commands_dropped_rx",
        translation_key="commands_dropped",
        translation_placeholders={"direction": "RX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="commands_dropped_tx",
        translation_key="commands_dropped",
        translation_placeholders={"direction": "TX"},
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="timeout_response",
        translation_key="timeout_response",
        state_class=SensorStateClass.TOTAL,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="rtt",
        translation_key="rtt",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ZWaveJSStatisticsSensorEntityDescription(
        key="last_seen",
        translation_key="last_seen",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
]

NODE_STATISTICS_KEY_MAP: dict[str, str] = {
    "commands_rx": "commandsRX",
    "commands_tx": "commandsTX",
    "commands_dropped_rx": "commandsDroppedRX",
    "commands_dropped_tx": "commandsDroppedTX",
    "timeout_response": "timeoutResponse",
    "rtt": "rtt",
    "rssi": "rssi",
    "last_seen": "lastSeen",
}


def get_entity_description(
    data: NumericSensorDataTemplateData,
) -> SensorEntityDescription:
    """Return the entity description for the given data."""
    data_description_key = data.entity_description_key or ""
    data_unit = data.unit_of_measurement or ""
    return ENTITY_DESCRIPTION_KEY_UNIT_MAP.get(
        (data_description_key, data_unit),
        ENTITY_DESCRIPTION_KEY_MAP.get(
            data_description_key,
            SensorEntityDescription(
                key="base_sensor", native_unit_of_measurement=data.unit_of_measurement
            ),
        ),
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave sensor from config entry."""
    client = config_entry.runtime_data.client
    driver = client.driver
    assert driver is not None  # Driver is ready before platforms are loaded.

    @callback
    def async_add_sensor(info: ZwaveDiscoveryInfo | NewZwaveDiscoveryInfo) -> None:
        """Add Z-Wave Sensor."""
        entities: list[ZWaveBaseEntity] = []

        if info.platform_data:
            data: NumericSensorDataTemplateData = info.platform_data
        else:
            data = NumericSensorDataTemplateData()

        entity_description = get_entity_description(data)

        if isinstance(info, NewZwaveDiscoveryInfo) and (
            entity_class := info.entity_class
        ) in (NewZWaveNumericSensor, NewZWaveMeterSensor):
            entities.append(entity_class(config_entry, driver, info))
        elif isinstance(info, NewZwaveDiscoveryInfo):
            pass  # other entity classes are not migrated yet
        elif info.platform_hint == "numeric_sensor":
            entities.append(
                ZWaveNumericSensor(
                    config_entry,
                    driver,
                    info,
                    entity_description,
                    data.unit_of_measurement,
                )
            )
        elif info.platform_hint == "notification":
            # prevent duplicate entities for values that are
            # already represented as binary sensors
            if is_valid_notification_binary_sensor(info):
                return
            entities.append(
                ZWaveListSensor(config_entry, driver, info, entity_description)
            )
        elif info.platform_hint == "list":
            entities.append(
                ZWaveListSensor(config_entry, driver, info, entity_description)
            )
        elif info.platform_hint == "config_parameter":
            entities.append(
                ZWaveConfigParameterSensor(
                    config_entry, driver, info, entity_description
                )
            )
        else:
            entities.append(ZwaveSensor(config_entry, driver, info, entity_description))

        async_add_entities(entities)

    @callback
    def async_add_controller_status_sensor() -> None:
        """Add controller status sensor."""
        async_add_entities([ZWaveControllerStatusSensor(config_entry, driver)])

    @callback
    def async_add_node_status_sensor(node: ZwaveNode) -> None:
        """Add node status sensor."""
        async_add_entities([ZWaveNodeStatusSensor(config_entry, driver, node)])

    @callback
    def async_add_statistics_sensors(node: ZwaveNode) -> None:
        """Add statistics sensors."""
        async_migrate_statistics_sensors(
            hass,
            driver,
            node,
            CONTROLLER_STATISTICS_KEY_MAP
            if driver.controller.own_node == node
            else NODE_STATISTICS_KEY_MAP,
        )
        async_add_entities(
            [
                ZWaveStatisticsSensor(
                    config_entry,
                    driver,
                    driver.controller if driver.controller.own_node == node else node,
                    entity_description,
                )
                for entity_description in (
                    ENTITY_DESCRIPTION_CONTROLLER_STATISTICS_LIST
                    if driver.controller.own_node == node
                    else ENTITY_DESCRIPTION_NODE_STATISTICS_LIST
                )
            ]
        )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{SENSOR_DOMAIN}",
            async_add_sensor,
        )
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_controller_status_sensor",
            async_add_controller_status_sensor,
        )
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_node_status_sensor",
            async_add_node_status_sensor,
        )
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_statistics_sensors",
            async_add_statistics_sensors,
        )
    )


class ZwaveSensor(ZWaveBaseEntity, SensorEntity):
    """Basic Representation of a Z-Wave sensor."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
        entity_description: SensorEntityDescription,
        unit_of_measurement: str | None = None,
    ) -> None:
        """Initialize a ZWaveSensorBase entity."""
        self.entity_description = entity_description
        super().__init__(config_entry, driver, info)
        self._attr_native_unit_of_measurement = unit_of_measurement

        # Entity class attributes
        self._attr_force_update = True
        if not entity_description.name or entity_description.name is Undefined:
            self._attr_name = self.generate_name(include_value_name=True)

    @property
    @override
    def native_value(self) -> StateType:
        """Return state of the sensor."""
        key = str(self.info.primary_value.value)
        if key not in self.info.primary_value.metadata.states:
            return self.info.primary_value.value
        return str(self.info.primary_value.metadata.states[key])

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return unit of measurement the value is expressed in."""
        if (unit := super().native_unit_of_measurement) is not None:
            return unit
        if self.info.primary_value.metadata.unit is None:
            return None
        return str(self.info.primary_value.metadata.unit)


class ZWaveNumericSensor(ZwaveSensor):
    """Representation of a Z-Wave Numeric sensor."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
        entity_description: SensorEntityDescription,
        unit_of_measurement: str | None = None,
    ) -> None:
        """Initialize a ZWaveBasicSensor entity."""
        super().__init__(
            config_entry, driver, info, entity_description, unit_of_measurement
        )
        if self.info.primary_value.command_class == CommandClass.BASIC:
            self._attr_name = self.generate_name(
                include_value_name=True, alternate_value_name="Basic"
            )

    @callback
    @override
    def on_value_update(self) -> None:
        """Handle scale changes for this value on value updated event."""
        data = NumericSensorDataTemplate().resolve_data(self.info.primary_value)
        self.entity_description = get_entity_description(data)
        self._attr_native_unit_of_measurement = data.unit_of_measurement

    @property
    @override
    def native_value(self) -> float | None:
        """Return state of the sensor."""
        if self.info.primary_value.value is None:
            return None
        return float(self.info.primary_value.value)


class NewZWaveNumericSensor(ZWaveBaseEntity, SensorEntity):
    """Representation of a Z-Wave Numeric sensor."""

    _attr_force_update = True

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize the entity."""
        super().__init__(config_entry, driver, info)
        entity_description = info.entity_description
        if not entity_description.name or entity_description.name is Undefined:
            self._attr_name = self.generate_name(include_value_name=True)
        self._scale_type = self._get_scale_type()

    def _get_scale_type(self) -> IntEnum | None:
        """Return the scale type of the value."""
        primary_value = self.info.primary_value
        scale_type_function: Callable[[ZwaveValue], IntEnum] | None
        match primary_value.command_class:
            case CommandClass.METER:
                scale_type_function = get_meter_scale_type
            case CommandClass.SENSOR_MULTILEVEL:
                scale_type_function = get_multilevel_sensor_scale_type
            case CommandClass.ENERGY_PRODUCTION:
                scale_type_function = get_energy_production_scale_type
            case _:
                scale_type_function = None
        if scale_type_function is None:
            return None
        try:
            scale_type = scale_type_function(primary_value)
        except UnknownValueData:
            return None

        return scale_type

    @callback
    @override
    def on_value_update(self) -> None:
        """Rediscover the entity when the scale has changed."""
        # Wait for the value update that follows the scale's metadata update,
        # so the rediscovered entity doesn't report the old value in the new scale.
        # The eagerly started task removes this entity before its state is written.
        if self._get_scale_type() is not self._scale_type:
            LOGGER.debug(
                "[%s] Scale changed for %s, removing for rediscovery",
                self.entity_id,
                self.info.primary_value.value_id,
            )
            self.config_entry.async_create_task(
                self.hass, self._async_remove_and_rediscover(self.info.primary_value)
            )

    @property
    @override
    def native_value(self) -> float | None:
        """Return state of the sensor."""
        if self.info.primary_value.value is None:
            return None
        return float(self.info.primary_value.value)


class NewZWaveMeterSensor(NewZWaveNumericSensor):
    """Representation of a Z-Wave Meter CC sensor."""

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, int | str] | None:
        """Return extra state attributes."""
        meter_type = get_meter_type(self.info.primary_value)
        return {
            ATTR_METER_TYPE: meter_type.value,
            ATTR_METER_TYPE_NAME: meter_type.name,
        }

    async def async_reset_meter(
        self, meter_type: int | None = None, value: int | None = None
    ) -> None:
        """Reset meter(s) on device."""
        node = self.info.node
        endpoint = self.info.primary_value.endpoint or 0
        options = {}
        if meter_type is not None:
            options[RESET_METER_OPTION_TYPE] = meter_type
        if value is not None:
            options[RESET_METER_OPTION_TARGET_VALUE] = value
        args = [options] if options else []
        try:
            await node.endpoints[endpoint].async_invoke_cc_api(
                CommandClass.METER, "reset", *args, wait_for_result=False
            )
        except BaseZwaveJSServerError as err:
            raise HomeAssistantError(
                f"Failed to reset meters on node {node} endpoint {endpoint}: {err}"
            ) from err
        LOGGER.debug(
            "Meters on node %s endpoint %s reset with the following options: %s",
            node,
            endpoint,
            options,
        )


class ZWaveListSensor(ZwaveSensor):
    """Representation of a Z-Wave Numeric sensor with multiple states."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
        entity_description: SensorEntityDescription,
        unit_of_measurement: str | None = None,
    ) -> None:
        """Initialize a ZWaveListSensor entity."""
        super().__init__(
            config_entry, driver, info, entity_description, unit_of_measurement
        )

        # Entity class attributes
        # Notification sensors use the notification event label as the name
        # (property_key_name/metadata.label, falling back to property_name)
        # https://github.com/zwave-js/node-zwave-js/blob/master/packages/config/config/notifications.json
        if info.platform_hint == "notification":
            self._attr_name = self.generate_name(
                alternate_value_name=(
                    info.primary_value.property_key_name
                    or info.primary_value.metadata.label
                    or info.primary_value.property_name
                )
            )
        else:
            self._attr_name = self.generate_name(
                alternate_value_name=info.primary_value.property_name,
                additional_info=[info.primary_value.property_key_name],
            )
        if self.info.primary_value.metadata.states:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(info.primary_value.metadata.states.values())
        self._logged_unmapped_values: set[str] = set()
        self._unmapped_issue_id: str | None = None
        self._unmapped_repair_values: dict[str, None] = {}

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()
        # Removing a node deletes its device before the entity is torn down,
        # so the issue ID can't be looked up at cleanup time.
        if (device := self._node_device) is not None:
            self._unmapped_issue_id = (
                f"unmapped_enum_value.{device.id}.{self.info.primary_value.value_id}"
            )
        # A re-interview or metadata update may bring the value back on another
        # platform, so nothing would clear the repair later. If the value is
        # still unmapped, the next entity raises it again.
        self.async_on_remove(self._async_clear_unmapped_value)
        self.async_on_remove(
            self.info.node.on(EVENT_METADATA_UPDATED, self._async_states_updated)
        )
        self._async_update_unmapped_issue()

    @callback
    def _async_states_updated(self, event_data: dict) -> None:
        """Refresh the state and repair when states change without rediscovery."""
        if (
            event_data["value"].value_id == self.info.primary_value.value_id
            and not self.should_rediscover_on_metadata_update()
        ):
            self._async_update_unmapped_issue()
            self.async_write_ha_state()

    @callback
    @override
    def on_value_update(self) -> None:
        """Raise the unmapped value repair."""
        self._async_update_unmapped_issue()

    @property
    @override
    def native_value(self) -> StateType:
        """Return state of the sensor."""
        value: StateType = self.info.primary_value.value
        if value is None:
            return None
        states = self.info.primary_value.metadata.states
        if states and (key := str(value)) in states:
            return str(states[key])
        if self.device_class is SensorDeviceClass.ENUM:
            return None
        return value

    @property
    def _node_device(self) -> dr.DeviceEntry | None:
        """Return the node's device, which stays put when endpoints regroup."""
        return dr.async_get(self.hass).async_get_device_by_identifier(
            get_device_id(self.driver, self.info.node), self.config_entry.entry_id
        )

    @callback
    def _async_update_unmapped_issue(self) -> None:
        """Raise the repair for an unmapped value, or clear it once mapped.

        A mapped reading leaves the repair in place: notification values often
        drop back to idle right after an event, which would clear the repair
        before anyone sees it. It is cleared once the states cover every value
        that raised it.
        """
        states = self.info.primary_value.metadata.states
        if self._unmapped_repair_values:
            pending = {
                raw_value: None
                for raw_value in self._unmapped_repair_values
                if raw_value not in states
            }
            if not pending:
                self._unmapped_repair_values.clear()
                self._async_clear_unmapped_value()
            elif len(pending) != len(self._unmapped_repair_values):
                # Some values now map; keep the repair text on one that does not.
                self._unmapped_repair_values = pending
                self._async_raise_unmapped_issue(next(reversed(pending)))
        if (value := self.info.primary_value.value) is None:
            return
        if self.device_class is SensorDeviceClass.ENUM and str(value) not in states:
            self._async_report_unmapped_value(str(value))

    @callback
    def _async_report_unmapped_value(self, raw_value: str) -> None:
        """Report a value the device sent that is not in its metadata.

        Only notification values get their states from the interview, so only
        those raise a repair offering a re-interview. Config parameter and
        battery states come from the device config file and zwave-js itself,
        which a re-interview won't change, so those are only logged.
        """
        if self.info.primary_value.command_class != CommandClass.NOTIFICATION:
            if raw_value not in self._logged_unmapped_values:
                self._logged_unmapped_values.add(raw_value)
                LOGGER.warning(
                    "%s reported value %s, which is not one of its known states",
                    self.entity_id,
                    raw_value,
                )
            return
        if self._unmapped_issue_id is None or self._node_device is None:
            return
        self._unmapped_repair_values[raw_value] = None
        self._async_raise_unmapped_issue(raw_value)

    @callback
    def _async_raise_unmapped_issue(self, raw_value: str) -> None:
        """Create or refresh the re-interview repair for a raw value."""
        if (device := self._node_device) is None or (
            issue_id := self._unmapped_issue_id
        ) is None:
            return
        device_name = device.name_by_user or device.name or "Unknown device"
        placeholders = {
            "device_name": device_name,
            "entity_id": self.entity_id,
            "raw_value": raw_value,
        }
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            config_entry_id=self.config_entry.entry_id,
            data={"device_id": device.id, **placeholders},
            is_fixable=True,
            is_persistent=False,
            translation_key="unmapped_enum_value",
            translation_placeholders=placeholders,
            severity=ir.IssueSeverity.WARNING,
        )

    @callback
    def _async_clear_unmapped_value(self) -> None:
        """Clear the repair, keeping it if the user ignored it.

        An ignored issue is kept so the next unmapped reading stays hidden.
        """
        if (issue_id := self._unmapped_issue_id) is None:
            return
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, issue_id)
        if issue is not None and issue.dismissed_version is None:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @override
    async def async_removed_from_registry(self) -> None:
        """Drop the repair when the entity is deleted."""
        if (issue_id := self._unmapped_issue_id) is not None:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @callback
    @override
    def should_rediscover_on_metadata_update(self) -> bool:
        """Check if metadata states have changed."""
        return list(self.info.primary_value.metadata.states.values()) != (
            self._attr_options or []
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return state of the sensor."""
        value = super().native_value
        if (options := self.options) is not None and value not in options:
            # An enum sensor can't show a value the metadata has no state for.
            # The raw value is still in the 'value' attribute.
            return None
        return value

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Return the device specific state attributes."""
        if (value := self.info.primary_value.value) is None:
            return None
        # add the value's int value as property for multi-value (list) items
        return {ATTR_VALUE: value}


class ZWaveConfigParameterSensor(ZWaveListSensor):
    """Representation of a Z-Wave config parameter sensor."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
        entity_description: SensorEntityDescription,
        unit_of_measurement: str | None = None,
    ) -> None:
        """Initialize a ZWaveConfigParameterSensor entity."""
        super().__init__(
            config_entry, driver, info, entity_description, unit_of_measurement
        )

        property_key_name = self.info.primary_value.property_key_name
        # Entity class attributes
        self._attr_name = self.generate_name(
            alternate_value_name=self.info.primary_value.property_name,
            additional_info=[property_key_name] if property_key_name else None,
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Return the device specific state attributes."""
        if (value := self.info.primary_value.value) is None:
            return None
        # add the value's int value as property for multi-value (list) items
        return {ATTR_VALUE: value}


class ZWaveNodeStatusSensor(ZWaveNodeBaseEntity, SensorEntity):
    """Representation of a node status sensor."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "node_status"

    def __init__(
        self, config_entry: ZwaveJSConfigEntry, driver: Driver, node: ZwaveNode
    ) -> None:
        """Initialize a generic Z-Wave device entity."""
        super().__init__(driver, node)
        self.config_entry = config_entry
        self._attr_unique_id = f"{self._base_unique_id}.node_status"

    @callback
    def _status_changed(self, _: dict) -> None:
        """Call when status event is received."""
        self._attr_native_value = self.node.status.name.lower()
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()
        for evt in ("wake up", "sleep", "dead", "alive"):
            self.async_on_remove(self.node.on(evt, self._status_changed))
        self._attr_native_value: str = self.node.status.name.lower()
        self.async_write_ha_state()


class ZWaveControllerStatusSensor(ZWaveNodeBaseEntity, SensorEntity):
    """Representation of a controller status sensor."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "controller_status"

    def __init__(self, config_entry: ZwaveJSConfigEntry, driver: Driver) -> None:
        """Initialize a generic Z-Wave device entity."""
        self.controller = driver.controller
        node = self.controller.own_node
        assert node
        super().__init__(driver, node)
        self.config_entry = config_entry
        self._attr_unique_id = f"{self._base_unique_id}.controller_status"

    @callback
    def _status_changed(self, _: dict) -> None:
        """Call when status event is received."""
        self._attr_native_value = self.controller.status.name.lower()
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()
        self.async_on_remove(self.controller.on("status changed", self._status_changed))
        self._attr_native_value: str = self.controller.status.name.lower()


class ZWaveStatisticsSensor(ZWaveNodeBaseEntity, SensorEntity):
    """Representation of a node/controller statistics sensor."""

    entity_description: ZWaveJSStatisticsSensorEntityDescription
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        statistics_src: Controller | ZwaveNode,
        description: ZWaveJSStatisticsSensorEntityDescription,
    ) -> None:
        """Initialize a Z-Wave statistics entity."""
        self.statistics_src = statistics_src
        node = (
            statistics_src.own_node
            if isinstance(statistics_src, Controller)
            else statistics_src
        )
        assert node
        super().__init__(driver, node)
        self.entity_description = description
        self.config_entry = config_entry
        self._attr_unique_id = f"{self._base_unique_id}.statistics_{description.key}"

    @callback
    def _statistics_updated(self, event_data: dict) -> None:
        """Call when statistics updated event is received."""
        statistics = cast(
            ControllerStatistics | NodeStatistics, event_data["statistics_updated"]
        )
        self._set_statistics(statistics)
        self.async_write_ha_state()

    @callback
    def _set_statistics(
        self, statistics: ControllerStatistics | NodeStatistics
    ) -> None:
        """Set updated statistics."""
        try:
            self._attr_native_value = self.entity_description.convert(
                statistics, self.entity_description.key
            )
        except RssiErrorReceived as err:
            if err.error is RssiError.NOT_AVAILABLE:
                self._attr_available = False
                return
            self._attr_native_value = None
        # Reset available state.
        self._attr_available = True

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.statistics_src.on("statistics updated", self._statistics_updated)
        )

        # Set initial state
        self._set_statistics(self.statistics_src.statistics)


DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            type={ValueType.NUMBER},
            property={"level"},
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="battery_level",
            device_class=SensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, TemperatureScale.CELSIUS),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, sensor_type)
                for sensor_type in TEMPERATURE_SENSORS
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="temperature_celsius",
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, TemperatureScale.FAHRENHEIT),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, sensor_type)
                for sensor_type in TEMPERATURE_SENSORS
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="temperature_fahrenheit",
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, HumidityScale.PERCENTAGE_VALUE),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, sensor_type)
                for sensor_type in HUMIDITY_SENSORS
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="humidity_percentage",
            device_class=SensorDeviceClass.HUMIDITY,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, IlluminanceScale.LUX),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, sensor_type)
                for sensor_type in ILLUMINANCE_SENSORS
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="illuminance_lux",
            device_class=SensorDeviceClass.ILLUMINANCE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=LIGHT_LUX,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.ULTRAVIOLET),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, UltravioletScale.UV_INDEX),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="uv_index",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UV_INDEX,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.CARBON_MONOXIDE_LEVEL),
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    CarbonMonoxideLevelScale.PARTS_MILLION,
                ),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="co_ppm",
            device_class=SensorDeviceClass.CO,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.CARBON_DIOXIDE_LEVEL),
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    CarbonDioxideLevelScale.PARTS_MILLION,
                ),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="co2_ppm",
            device_class=SensorDeviceClass.CO2,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                # The air and water pressure kPa scales have the same value.
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, PressureScale.KILOPASCAL),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.WATER_PRESSURE),
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.SUCTION_PRESSURE),
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.DISCHARGE_PRESSURE),
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.BAROMETRIC_PRESSURE),
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.ATMOSPHERIC_PRESSURE),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="pressure_kpa",
            device_class=SensorDeviceClass.PRESSURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.KPA,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    PressureScale.POUND_PER_SQUARE_INCH,
                ),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.SUCTION_PRESSURE),
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.DISCHARGE_PRESSURE),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="pressure_psi",
            device_class=SensorDeviceClass.PRESSURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.PSI,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    AirPressureScale.INCHES_OF_MERCURY,
                ),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.BAROMETRIC_PRESSURE),
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.ATMOSPHERIC_PRESSURE),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="pressure_inhg",
            device_class=SensorDeviceClass.PRESSURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.INHG,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.BLOOD_PRESSURE),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, BloodPressureScale.SYSTOLIC),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="pressure_mmhg",
            device_class=SensorDeviceClass.PRESSURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.MMHG,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.CURRENT),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, CurrentScale.AMPERE),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="current_ampere",
            device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.VOLTAGE),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, VoltageScale.VOLT),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="voltage_volt",
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.VOLTAGE),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, VoltageScale.MILLIVOLT),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="voltage_millivolt",
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (
                    CC_SPECIFIC_SENSOR_TYPE,
                    MultilevelSensorType.WATER_OXIDATION_REDUCTION_POTENTIAL,
                ),
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    WaterOxidationReductionPotentialScale.MILLIVOLT,
                ),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="water_oxidation_reduction_potential_millivolt",
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.POWER),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, MultilevelSensorPowerScale.WATT),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="power_watt",
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPower.WATT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    RfSignalStrengthScale.POWER_LEVEL,
                ),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, sensor_type)
                for sensor_type in SIGNAL_STRENGTH_SENSORS
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="signal_strength_dbm",
            device_class=SensorDeviceClass.SIGNAL_STRENGTH,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.AMPERE),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_current",
            device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (METER_CC_SPECIFIC_SCALE, ElectricScale.KILOWATT_HOUR),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (CC_SPECIFIC_METER_TYPE, MeterType.HEATING),
                (CC_SPECIFIC_METER_TYPE, MeterType.COOLING),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_energy",
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.WATT),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_power",
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPower.WATT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.VOLT),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_voltage",
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.POWER_FACTOR),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_power_factor",
            device_class=SensorDeviceClass.POWER_FACTOR,
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.KILOVOLT_AMPERE_HOUR),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_kvah",
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement="kVAh",
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.KILOVOLT_AMPERE_REACTIVE),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_kvar",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement="kVar",
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (METER_CC_SPECIFIC_SCALE, ElectricScale.KILOVOLT_AMPERE_REACTIVE_HOUR),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_kvarh",
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement="kVarh",
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                # Gas and water pulse count scales share this value.
                (METER_CC_SPECIFIC_SCALE, ElectricScale.PULSE_COUNT),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.ELECTRIC),
                (CC_SPECIFIC_METER_TYPE, MeterType.GAS),
                (CC_SPECIFIC_METER_TYPE, MeterType.WATER),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_pulse_count",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                # The water cubic meter scale shares this value.
                (METER_CC_SPECIFIC_SCALE, GasScale.CUBIC_METER),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.GAS),
                (CC_SPECIFIC_METER_TYPE, MeterType.WATER),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_volume_cubic_meters",
            native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                # The water cubic feet scale shares this value.
                (METER_CC_SPECIFIC_SCALE, GasScale.CUBIC_FEET),
            },
            any_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.GAS),
                (CC_SPECIFIC_METER_TYPE, MeterType.WATER),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_volume_cubic_feet",
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfVolume.CUBIC_FEET,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
            all_available_cc_specific={
                (CC_SPECIFIC_METER_TYPE, MeterType.WATER),
                (METER_CC_SPECIFIC_SCALE, WaterScale.US_GALLON),
            },
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter_volume_gallons",
            native_unit_of_measurement=UnitOfVolume.GALLONS,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            type={ValueType.NUMBER},
            property={VALUE_PROPERTY},
        ),
        entity_class=NewZWaveMeterSensor,
        entity_description=SensorEntityDescription(
            key="meter",
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.ENERGY_PRODUCTION},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_PARAMETER, EnergyProductionParameter.POWER),
                (ENERGY_PRODUCTION_CC_SPECIFIC_SCALE, PowerScale.WATTS),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="energy_production_power",
            name="Energy production power",
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPower.WATT,
        ),
    ),
]
