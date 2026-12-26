"""Support for Broadlink sensors."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfDensity,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfRatio,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import BROADLINK_DATA
from .entity import BroadlinkEntity


@dataclass(frozen=True, kw_only=True)
class BroadlinkSensorEntityDescription(SensorEntityDescription):
    """Description of a Broadlink sensor entity."""

    # Coordinator data key that reports whether the sensor's source is online.
    availability_key: str | None = None


SENSOR_TYPES: tuple[BroadlinkSensorEntityDescription, ...] = (
    BroadlinkSensorEntityDescription(
        key="temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="air_quality",
        device_class=SensorDeviceClass.AQI,
    ),
    BroadlinkSensorEntityDescription(
        key="pm10",
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.PM10,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="pm2_5",
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.PM25,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="pm1",
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.PM1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="humidity",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="light",
        translation_key="light",
    ),
    BroadlinkSensorEntityDescription(
        key="noise",
        translation_key="noise",
    ),
    BroadlinkSensorEntityDescription(
        key="power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="volt",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="overload",
        translation_key="overload",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="totalconsum",
        translation_key="total_consumption",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    BroadlinkSensorEntityDescription(
        key="tvoc",
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="formaldehyde",
        translation_key="formaldehyde",
        native_unit_of_measurement=UnitOfDensity.MILLIGRAMS_PER_CUBIC_METER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    BroadlinkSensorEntityDescription(
        key="co2",
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

# The LM05 reports temperature and humidity of the LIFAair purifier it is paired
# with, which can be offline independently of the station.
LIFAAIR_SENSOR_TYPE_OVERRIDES: dict[str, BroadlinkSensorEntityDescription] = {
    "temperature": BroadlinkSensorEntityDescription(
        key="temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        availability_key="purifier_online",
    ),
    "humidity": BroadlinkSensorEntityDescription(
        key="humidity",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        availability_key="purifier_online",
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Broadlink sensor."""
    device = hass.data[BROADLINK_DATA].devices[config_entry.entry_id]
    if TYPE_CHECKING:
        assert device.update_manager is not None
    coordinator = device.update_manager.coordinator
    # These devices have optional sensors that read 0 when absent, so their
    # entities are only added once the sensor reports a value.
    optional_sensors = device.api.type in {"RM4PRO", "RM4MINI"}
    added_keys: set[str] = set()
    descriptions = SENSOR_TYPES
    if device.api.type == "LIFAAIR":
        descriptions = tuple(
            LIFAAIR_SENSOR_TYPE_OVERRIDES.get(description.key, description)
            for description in SENSOR_TYPES
        )

    @callback
    def _async_add_sensors() -> None:
        sensor_data = coordinator.data
        if TYPE_CHECKING:
            assert sensor_data is not None
        sensors = [
            BroadlinkSensor(device, description)
            for description in descriptions
            if description.key in sensor_data
            and description.key not in added_keys
            and (sensor_data[description.key] != 0 or not optional_sensors)
        ]
        if sensors:
            added_keys.update(sensor.entity_description.key for sensor in sensors)
            async_add_entities(sensors)

    _async_add_sensors()
    if optional_sensors:
        config_entry.async_on_unload(coordinator.async_add_listener(_async_add_sensors))


class BroadlinkSensor(BroadlinkEntity, SensorEntity):
    """Representation of a Broadlink sensor."""

    entity_description: BroadlinkSensorEntityDescription

    _attr_has_entity_name = True

    def __init__(self, device, description: BroadlinkSensorEntityDescription) -> None:
        """Initialize the sensor."""
        super().__init__(device)
        self.entity_description = description

        self._attr_native_value = self._coordinator.data[description.key]
        self._attr_unique_id = f"{device.unique_id}-{description.key}"

    @override
    def _update_state(self, data):
        """Update the state of the entity."""
        if (availability_key := self.entity_description.availability_key) is not None:
            self._attr_available = data[availability_key]
        self._attr_native_value = data[self.entity_description.key]
