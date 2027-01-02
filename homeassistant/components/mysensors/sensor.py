"""Support for MySensors sensors."""

from typing import override

from awesomeversion import AwesomeVersion
from mysensors.const_24 import Presentation, SetReq

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    LIGHT_LUX,
    PERCENTAGE,
    Platform,
    UnitOfApparentPower,
    UnitOfConductivity,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfLength,
    UnitOfMass,
    UnitOfPower,
    UnitOfReactivePower,
    UnitOfSoundPressure,
    UnitOfTemperature,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.unit_system import METRIC_SYSTEM

from .const import ATTR_NODE_ID, MYSENSORS_NODE_DISCOVERY, NodeDiscoveryInfo
from .entity import MySensorNodeEntity, MySensorsChildEntity
from .models import MySensorsConfigEntry, MySensorsDiscoverySchema


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MySensorsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up this platform for a specific ConfigEntry(==Gateway)."""
    config_entry.runtime_data.add_entities[Platform.SENSOR] = async_add_entities

    @callback
    def async_node_discover(discovery_info: NodeDiscoveryInfo) -> None:
        """Add battery sensor for each MySensors node."""
        node_id = discovery_info[ATTR_NODE_ID]
        async_add_entities([MyBatterySensor(config_entry, node_id)])

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            MYSENSORS_NODE_DISCOVERY.format(config_entry.entry_id),
            async_node_discover,
        ),
    )


class MyBatterySensor(MySensorNodeEntity, SensorEntity):
    """Battery sensor of MySensors node."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_force_update = True

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID for use in home assistant."""
        return f"{self.gateway_id}-{self.node_id}-battery"

    @property
    @override
    def name(self) -> str:
        """Return the name of this entity."""
        return f"{self.node_name} Battery"

    @callback
    @override
    def _async_update_callback(self) -> None:
        """Update the controller with the latest battery level."""
        self._attr_native_value = self._node.battery_level
        self.async_write_ha_state()


class MySensorsSensor(MySensorsChildEntity, SensorEntity):
    """Representation of a MySensors Sensor child node."""

    _attr_force_update = True

    @property
    @override
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        return self._values.get(self.value_type)

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement of this entity."""
        set_req = self.gateway.const.SetReq
        if (
            AwesomeVersion(self.gateway.protocol_version) >= AwesomeVersion("1.5")
            and set_req.V_UNIT_PREFIX in self._values
        ):
            custom_unit: str = self._values[set_req.V_UNIT_PREFIX]
            return custom_unit

        if set_req(self.value_type) == set_req.V_TEMP:
            if self.hass.config.units is METRIC_SYSTEM:
                return UnitOfTemperature.CELSIUS
            return UnitOfTemperature.FAHRENHEIT

        return self.entity_description.native_unit_of_measurement


DISCOVERY_SCHEMAS: list[MySensorsDiscoverySchema] = [
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_TEMP",
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_TEMP, Presentation.S_WATER_QUALITY}),
        primary_value_types=(SetReq.V_TEMP,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_HUM",
            native_unit_of_measurement=PERCENTAGE,
            device_class=SensorDeviceClass.HUMIDITY,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_HUM}),
        primary_value_types=(SetReq.V_HUM,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_PRESSURE",
            icon="mdi:gauge",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_BARO}),
        primary_value_types=(SetReq.V_PRESSURE,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_FORECAST",
            icon="mdi:weather-partly-cloudy",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_BARO}),
        primary_value_types=(SetReq.V_FORECAST,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_RAIN",
            icon="mdi:weather-rainy",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_RAIN}),
        primary_value_types=(SetReq.V_RAIN,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_RAINRATE",
            icon="mdi:weather-rainy",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_RAIN}),
        primary_value_types=(SetReq.V_RAINRATE,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_WIND",
            icon="mdi:weather-windy",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WIND}),
        primary_value_types=(SetReq.V_WIND,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_GUST",
            icon="mdi:weather-windy",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WIND}),
        primary_value_types=(SetReq.V_GUST,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_DIRECTION",
            native_unit_of_measurement=DEGREE,
            icon="mdi:compass",
            device_class=SensorDeviceClass.WIND_DIRECTION,
            state_class=SensorStateClass.MEASUREMENT_ANGLE,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WIND}),
        primary_value_types=(SetReq.V_DIRECTION,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_WEIGHT",
            native_unit_of_measurement=UnitOfMass.KILOGRAMS,
            device_class=SensorDeviceClass.WEIGHT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WEIGHT}),
        primary_value_types=(SetReq.V_WEIGHT,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_DISTANCE",
            native_unit_of_measurement=UnitOfLength.METERS,
            device_class=SensorDeviceClass.DISTANCE,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_DISTANCE}),
        primary_value_types=(SetReq.V_DISTANCE,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_IMPEDANCE",
            native_unit_of_measurement="ohm",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_MULTIMETER, Presentation.S_WEIGHT}),
        primary_value_types=(SetReq.V_IMPEDANCE,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_WATT",
            native_unit_of_measurement=UnitOfPower.WATT,
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_POWER}),
        primary_value_types=(SetReq.V_WATT,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_KWH",
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_POWER}),
        primary_value_types=(SetReq.V_KWH,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_LIGHT_LEVEL",
            native_unit_of_measurement=PERCENTAGE,
            icon="mdi:white-balance-sunny",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_LIGHT_LEVEL}),
        primary_value_types=(SetReq.V_LIGHT_LEVEL,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            # The documentation on this measurement is inconsistent.
            # Better not to set a device class here yet.
            key="V_FLOW",
            native_unit_of_measurement=UnitOfLength.METERS,
            icon="mdi:gauge",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_GAS, Presentation.S_WATER}),
        primary_value_types=(SetReq.V_FLOW,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_VOLUME",
            native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
            device_class=SensorDeviceClass.VOLUME,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_GAS, Presentation.S_WATER}),
        primary_value_types=(SetReq.V_VOLUME,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_LEVEL_S_SOUND",
            native_unit_of_measurement=UnitOfSoundPressure.DECIBEL,
            device_class=SensorDeviceClass.SOUND_PRESSURE,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_SOUND}),
        primary_value_types=(SetReq.V_LEVEL,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_LEVEL_S_VIBRATION",
            native_unit_of_measurement=UnitOfFrequency.HERTZ,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_VIBRATION}),
        primary_value_types=(SetReq.V_LEVEL,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_LEVEL_S_LIGHT_LEVEL",
            native_unit_of_measurement=LIGHT_LUX,
            device_class=SensorDeviceClass.ILLUMINANCE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_LIGHT_LEVEL}),
        primary_value_types=(SetReq.V_LEVEL,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_LEVEL_S_MOISTURE",
            native_unit_of_measurement=PERCENTAGE,
            icon="mdi:water-percent",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_MOISTURE}),
        primary_value_types=(SetReq.V_LEVEL,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_VOLTAGE",
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_MULTIMETER}),
        primary_value_types=(SetReq.V_VOLTAGE,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_CURRENT",
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_MULTIMETER}),
        primary_value_types=(SetReq.V_CURRENT,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_IR_RECORD",
            icon="mdi:remote",
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_IR}),
        primary_value_types=(SetReq.V_IR_RECORD,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_PH",
            device_class=SensorDeviceClass.PH,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WATER_QUALITY}),
        primary_value_types=(SetReq.V_PH,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_ORP",
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
            device_class=SensorDeviceClass.VOLTAGE,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WATER_QUALITY}),
        primary_value_types=(SetReq.V_ORP,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_EC",
            native_unit_of_measurement=UnitOfConductivity.MICROSIEMENS_PER_CM,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_WATER_QUALITY}),
        primary_value_types=(SetReq.V_EC,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_VAR",
            native_unit_of_measurement=UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_POWER}),
        primary_value_types=(SetReq.V_VAR,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(
            key="V_VA",
            native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
            device_class=SensorDeviceClass.APPARENT_POWER,
        ),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_POWER}),
        primary_value_types=(SetReq.V_VA,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_UV"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_UV}),
        primary_value_types=(SetReq.V_UV,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_POWER_FACTOR"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_POWER}),
        primary_value_types=(SetReq.V_POWER_FACTOR,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_IR_RECEIVE"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_IR}),
        primary_value_types=(SetReq.V_IR_RECEIVE,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_LEVEL"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_AIR_QUALITY, Presentation.S_DUST}),
        primary_value_types=(SetReq.V_LEVEL,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_SCENE_ON"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_SCENE_CONTROLLER}),
        primary_value_types=(SetReq.V_SCENE_ON,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_SCENE_OFF"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_SCENE_CONTROLLER}),
        primary_value_types=(SetReq.V_SCENE_OFF,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_RGB"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_COLOR_SENSOR}),
        primary_value_types=(SetReq.V_RGB,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_TEXT"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_INFO}),
        primary_value_types=(SetReq.V_TEXT,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_POSITION"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_GPS}),
        primary_value_types=(SetReq.V_POSITION,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_VAR1"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_CUSTOM}),
        primary_value_types=(SetReq.V_VAR1,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_VAR2"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_CUSTOM}),
        primary_value_types=(SetReq.V_VAR2,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_VAR3"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_CUSTOM}),
        primary_value_types=(SetReq.V_VAR3,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_VAR4"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_CUSTOM}),
        primary_value_types=(SetReq.V_VAR4,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_VAR5"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_CUSTOM}),
        primary_value_types=(SetReq.V_VAR5,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=SensorEntityDescription(key="V_CUSTOM"),
        entity_class=MySensorsSensor,
        child_types=frozenset({Presentation.S_CUSTOM}),
        primary_value_types=(SetReq.V_CUSTOM,),
    ),
]
