"""Representation of Z-Wave sensors."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, Any, cast, override

from zwave_js_server.const import CURRENT_VALUE_PROPERTY, CommandClass, RssiError
from zwave_js_server.const.command_class.energy_production import (
    CC_SPECIFIC_PARAMETER,
    CC_SPECIFIC_SCALE as ENERGY_PRODUCTION_CC_SPECIFIC_SCALE,
    EnergyProductionParameter,
    PowerScale,
    TodaysProductionScale,
    TotalProductionScale,
    TotalTimeScale,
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
    BasisMetabolicRateScale,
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
from zwave_js_server.model.value import (
    ConfigurationValue,
    ConfigurationValueType,
    Value as ZwaveValue,
)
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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType, Undefined

from .binary_sensor import is_valid_notification_binary_sensor
from .const import (
    ATTR_METER_TYPE,
    ATTR_METER_TYPE_NAME,
    ATTR_VALUE,
    BASIC_TARGET_VALUE_SCHEMA,
    CONFIG_PARAMETER_READABLE_VALUE_SCHEMA,
    DOMAIN,
    LOGGER,
)
from .entity import NewZwaveDiscoveryInfo, ZWaveBaseEntity, ZWaveNodeBaseEntity
from .models import (
    NewZWaveDiscoverySchema,
    ValueType,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0

OPTION_PREVIOUS_UNIT = "previous_unit_of_measurement"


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
    def async_add_sensor(info: NewZwaveDiscoveryInfo) -> None:
        """Add Z-Wave Sensor."""
        async_add_entities([info.entity_class(config_entry, driver, info)])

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


class NewZWaveSensor(ZWaveBaseEntity, SensorEntity):
    """Representation of a Z-Wave sensor that shows the raw value.

    This class itself shows no state labels and has no unit, so use it
    directly only for values that zwave-js defines without states and
    without a unit. Subclasses add units or states.
    """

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

    @property
    @override
    def native_value(self) -> StateType:
        """Return state of the sensor."""
        return self.info.primary_value.value


class NewZWaveNumericSensor(NewZWaveSensor):
    """Representation of a Z-Wave Numeric sensor."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize the entity."""
        super().__init__(config_entry, driver, info)
        self._scale_type = self._get_scale_type()

    @override
    async def async_prepare_to_add_to_hass(self) -> None:
        """Keep the unit while the scale has no device class."""
        self._async_update_previous_unit()
        await super().async_prepare_to_add_to_hass()

    @callback
    def _async_update_previous_unit(self) -> None:
        """Store or restore the unit the entity had with a device class."""
        registry = er.async_get(self.hass)
        if TYPE_CHECKING:
            assert self.unique_id is not None
        if not (
            entity_id := registry.async_get_entity_id(
                SENSOR_DOMAIN, DOMAIN, self.unique_id
            )
        ):
            return
        registry_entry = registry.entities[entity_id]

        # The sensor platform only preserves the registry entry unit for sensors
        # with a device class, so store the unit before it is overwritten.
        if self.device_class is None:
            if (
                registry_entry.original_device_class is not None
                and registry_entry.unit_of_measurement is not None
            ):
                registry.async_update_entity_options(
                    entity_id,
                    DOMAIN,
                    {OPTION_PREVIOUS_UNIT: registry_entry.unit_of_measurement},
                )
            return

        if (options := registry_entry.options.get(DOMAIN)) is None:
            return
        # The sensor platform converts to the registry entry unit, so this must run
        # before the sensor platform compares that unit with the native unit.
        # Without a registry entry unit, the sensor platform must pick the unit,
        # because the unit system can have changed.
        if registry_entry.unit_of_measurement is not None:
            registry.async_update_entity(
                entity_id, unit_of_measurement=options[OPTION_PREVIOUS_UNIT]
            )
        registry.async_update_entity_options(entity_id, DOMAIN, None)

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


class NewZWaveFallbackNumericSensor(NewZWaveNumericSensor):
    """Representation of a Z-Wave numeric sensor with the unit from metadata.

    The unit is the value metadata unit as it is, for sensor types and scales
    that have no Home Assistant unit in their entity description.
    """

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return unit of measurement the value is expressed in."""
        if (unit := self.info.primary_value.metadata.unit) is None:
            return None
        return str(unit)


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


class NewZWaveListSensor(ZWaveBaseEntity, SensorEntity):
    """Representation of a Z-Wave enum sensor with options from metadata states."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_force_update = True
    _attr_options: list[str]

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
            self._attr_name = self.generate_name(
                alternate_value_name=info.primary_value.property_name,
                additional_info=[info.primary_value.property_key_name],
            )
        self._attr_options = list(info.primary_value.metadata.states.values())

    @callback
    @override
    def should_rediscover_on_metadata_update(self) -> bool:
        """Check if metadata states have changed."""
        return (
            list(self.info.primary_value.metadata.states.values()) != self._attr_options
        )

    @property
    @override
    def native_value(self) -> str | None:
        """Return state of the sensor."""
        if (value := self.info.primary_value.value) is None:
            return None
        state = self.info.primary_value.metadata.states.get(str(value))
        if state is None or state not in self._attr_options:
            # The sensor can't show a value its options have no state for.
            # The raw value is still in the 'value' attribute.
            return None
        return str(state)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the device specific state attributes."""
        if (value := self.info.primary_value.value) is None:
            return None
        # add the value's int value as property for multi-value (list) items
        return {ATTR_VALUE: value}


class NewZWaveNotificationSensor(NewZWaveSensor):
    """Representation of a Z-Wave Notification CC sensor.

    Whether the sensor is an enum sensor is decided when it is created,
    from the metadata states of the value.
    """

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize the entity."""
        super().__init__(config_entry, driver, info)
        # Notification sensors use the notification event label as the name
        # (property_key_name/metadata.label, falling back to property_name)
        # https://github.com/zwave-js/node-zwave-js/blob/master/packages/config/config/notifications.json
        self._attr_name = self.generate_name(
            alternate_value_name=(
                info.primary_value.property_key_name
                or info.primary_value.metadata.label
                or info.primary_value.property_name
            )
        )
        if states := info.primary_value.metadata.states:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(states.values())

    @callback
    @override
    def should_rediscover_on_metadata_update(self) -> bool:
        """Check if metadata states have changed.

        A config update can add or remove states at runtime, so the entity is
        then removed and added again as an enum or a plain sensor.
        """
        return list(self.info.primary_value.metadata.states.values()) != (
            self.options or []
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return state of the sensor."""
        value = self.info.primary_value.value
        if (options := self.options) is None:
            return value
        state = self.info.primary_value.metadata.states.get(str(value))
        if state is None or state not in options:
            # An enum sensor can't show a value the metadata has no state for.
            # The raw value is still in the 'value' attribute.
            return None
        return str(state)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the device specific state attributes."""
        if (value := self.info.primary_value.value) is None:
            return None
        # add the value's int value as property for multi-value (list) items
        return {ATTR_VALUE: value}


class ZWaveConfigParameterSensor(ZWaveBaseEntity, SensorEntity):
    """Representation of a Z-Wave config parameter sensor.

    Whether the sensor is an enum sensor is decided when it is created,
    from the metadata states of the value.
    """

    _attr_force_update = True

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveConfigParameterSensor entity."""
        super().__init__(config_entry, driver, info)

        property_key_name = self.info.primary_value.property_key_name
        # Entity class attributes
        self._attr_name = self.generate_name(
            alternate_value_name=self.info.primary_value.property_name,
            additional_info=[property_key_name] if property_key_name else None,
        )
        if states := info.primary_value.metadata.states:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(states.values())

    @callback
    @override
    def should_rediscover_on_metadata_update(self) -> bool:
        """Check if metadata states have changed.

        A config update can add or remove states at runtime, so the entity is
        then removed and added again as an enum or a plain sensor.
        """
        return list(self.info.primary_value.metadata.states.values()) != (
            self.options or []
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return state of the sensor."""
        value = self.info.primary_value.value
        state = self.info.primary_value.metadata.states.get(str(value), value)
        if (options := self.options) is not None and state not in options:
            # An enum sensor can't show a value the metadata has no state for.
            # The raw value is still in the 'value' attribute.
            return None
        return state

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return unit of measurement the value is expressed in."""
        if (unit := self.info.primary_value.metadata.unit) is None:
            return None
        return str(unit)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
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


def _is_read_only_non_boolean_config_parameter(value: ZwaveValue) -> bool:
    """Return if the Configuration CC value is a read-only non-boolean parameter."""
    return (
        not value.metadata.writeable
        and cast(ConfigurationValue, value).configuration_value_type
        != ConfigurationValueType.BOOLEAN
    )


def _is_not_notification_binary_sensor(value: ZwaveValue) -> bool:
    """Return if the notification CC value isn't exposed as binary sensors."""
    return not is_valid_notification_binary_sensor(value)


DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            type={ValueType.NUMBER},
            property={"chargingStatus", "rechargeOrReplace"},
        ),
        entity_class=NewZWaveListSensor,
        entity_description=SensorEntityDescription(
            key="battery_list_state",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
    ),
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
            command_class={CommandClass.BATTERY},
            type={ValueType.NUMBER},
            property={"maximumCapacity"},
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="battery_maximum_capacity",
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            entity_registry_enabled_default=False,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BATTERY},
            type={ValueType.NUMBER},
            property={"temperature"},
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="battery_temperature",
            device_class=SensorDeviceClass.TEMPERATURE,
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            entity_registry_enabled_default=False,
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
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.ENERGY_PRODUCTION},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_PARAMETER, EnergyProductionParameter.TOTAL_PRODUCTION),
                (ENERGY_PRODUCTION_CC_SPECIFIC_SCALE, TotalProductionScale.WATT_HOURS),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="energy_production_total",
            name="Energy production total",
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.ENERGY_PRODUCTION},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_PARAMETER, EnergyProductionParameter.TODAYS_PRODUCTION),
                (ENERGY_PRODUCTION_CC_SPECIFIC_SCALE, TodaysProductionScale.WATT_HOURS),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="energy_production_today",
            name="Energy production today",
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.ENERGY_PRODUCTION},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_PARAMETER, EnergyProductionParameter.TOTAL_TIME),
                (ENERGY_PRODUCTION_CC_SPECIFIC_SCALE, TotalTimeScale.SECONDS),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="energy_production_time_seconds",
            name="Energy production time",
            device_class=SensorDeviceClass.DURATION,
            native_unit_of_measurement=UnitOfTime.SECONDS,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.ENERGY_PRODUCTION},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_PARAMETER, EnergyProductionParameter.TOTAL_TIME),
                (ENERGY_PRODUCTION_CC_SPECIFIC_SCALE, TotalTimeScale.HOURS),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="energy_production_time_hours",
            device_class=SensorDeviceClass.DURATION,
            native_unit_of_measurement=UnitOfTime.HOURS,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BASIC},
            type={ValueType.NUMBER},
            property={CURRENT_VALUE_PROPERTY},
        ),
        absent_values=[BASIC_TARGET_VALUE_SCHEMA],
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="basic_current_value", name="Basic"
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_ALARM},
            property={"severity"},
            type={ValueType.NUMBER},
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="sensor_alarm_severity",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_ALARM},
            property={"duration"},
            type={ValueType.NUMBER},
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="sensor_alarm_duration",
            native_unit_of_measurement=UnitOfTime.SECONDS,
        ),
    ),
    # alarmType, alarmLevel (Notification CC)
    # No allow_multi: the fallback notification schema below must not get the
    # value. zwave-js defines these values without states, so the Notification
    # CC idle button never matches them.
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            property={"alarmType", "alarmLevel"},
            type={ValueType.NUMBER},
        ),
        entity_class=NewZWaveSensor,
        entity_description=SensorEntityDescription(
            key="notification_alarm",
            entity_registry_enabled_default=False,
        ),
    ),
    # fallback sensors within Notification CC
    # allow_multi so the Notification CC idle button also gets the value
    # values that are exposed as binary sensors are not discovered as sensors
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
        ),
        primary_value_filter=_is_not_notification_binary_sensor,
        allow_multi=True,
        entity_class=NewZWaveNotificationSensor,
        entity_description=SensorEntityDescription(key="notification"),
    ),
    # Multilevel Sensor values that no schema above matches.
    # The sensor types and scales below have a state class or a unit,
    # but no device class.
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.CARBON_MONOXIDE_LEVEL),
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    CarbonMonoxideLevelScale.MOLE_PER_CUBIC_METER,
                ),
            },
        ),
        entity_class=NewZWaveFallbackNumericSensor,
        entity_description=SensorEntityDescription(
            key="co_mole_per_cubic_meter",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.BASIS_METABOLIC_RATE),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, BasisMetabolicRateScale.JOULE),
            },
        ),
        entity_class=NewZWaveFallbackNumericSensor,
        entity_description=SensorEntityDescription(
            key="basis_metabolic_rate_joule",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.HUMIDITY),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, HumidityScale.ABSOLUTE_HUMIDITY),
            },
        ),
        entity_class=NewZWaveFallbackNumericSensor,
        entity_description=SensorEntityDescription(
            key="humidity_absolute",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.ILLUMINANCE),
                (
                    MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE,
                    IlluminanceScale.PERCENTAGE_VALUE,
                ),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="illuminance_percentage",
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
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.RF_SIGNAL_STRENGTH),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, RfSignalStrengthScale.RSSI),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="signal_strength_rssi",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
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
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.POWER),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, MultilevelSensorPowerScale.BTU_H),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="power_btu_per_hour",
            native_unit_of_measurement=UnitOfPower.BTU_PER_HOUR,
        ),
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
            all_available_cc_specific={
                (CC_SPECIFIC_SENSOR_TYPE, MultilevelSensorType.CURRENT),
                (MULTILEVEL_SENSOR_CC_SPECIFIC_SCALE, CurrentScale.MILLIAMPERE),
            },
        ),
        entity_class=NewZWaveNumericSensor,
        entity_description=SensorEntityDescription(
            key="current_milliampere",
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        ),
    ),
    # All other Multilevel Sensor values, also those with an unknown sensor
    # type or scale. The entity is rediscovered when the scale changes, so a
    # value that gets a known scale moves to its specific schema.
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SENSOR_MULTILEVEL},
            type={ValueType.NUMBER},
        ),
        entity_class=NewZWaveFallbackNumericSensor,
        entity_description=SensorEntityDescription(key="multilevel_sensor"),
    ),
    # Configuration CC parameters
    NewZWaveDiscoverySchema(
        platform=Platform.SENSOR,
        primary_value=CONFIG_PARAMETER_READABLE_VALUE_SCHEMA,
        primary_value_filter=_is_read_only_non_boolean_config_parameter,
        entity_description=SensorEntityDescription(
            key="config_parameter",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveConfigParameterSensor,
    ),
]
