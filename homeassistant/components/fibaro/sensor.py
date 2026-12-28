"""Support for Fibaro sensors."""

from collections.abc import Mapping
from contextlib import suppress
import logging
from typing import Any, override

from pyfibaro.fibaro_device import DeviceModel

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    EntityCategory,
    Platform,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfRatio,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import Undefined
from homeassistant.util import convert

from . import FibaroConfigEntry, FibaroController
from .entity import FibaroEntity

_LOGGER = logging.getLogger(__name__)

# List of known sensors which represents a fibaro device
MAIN_SENSOR_TYPES: dict[str, SensorEntityDescription] = {
    "com.fibaro.temperatureSensor": SensorEntityDescription(
        key="com.fibaro.temperatureSensor",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "com.fibaro.smokeSensor": SensorEntityDescription(
        key="com.fibaro.smokeSensor",
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        icon="mdi:fire",
    ),
    "CO2": SensorEntityDescription(
        key="CO2",
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "com.fibaro.humiditySensor": SensorEntityDescription(
        key="com.fibaro.humiditySensor",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "com.fibaro.lightSensor": SensorEntityDescription(
        key="com.fibaro.lightSensor",
        native_unit_of_measurement=LIGHT_LUX,
        device_class=SensorDeviceClass.ILLUMINANCE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "com.fibaro.energyMeter": SensorEntityDescription(
        key="com.fibaro.energyMeter",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
}

# List of additional sensors which are created based on a property
# The key is the property name
ADDITIONAL_SENSOR_TYPES: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key="power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

BATTERY_SENSOR_TYPE = SensorEntityDescription(
    key="battery",
    native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
    device_class=SensorDeviceClass.BATTERY,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
)

FIBARO_TO_HASS_UNIT: dict[str, str] = {
    "lux": LIGHT_LUX,
    "C": UnitOfTemperature.CELSIUS,
    "F": UnitOfTemperature.FAHRENHEIT,
}

FIBARO_TO_HASS_DEVICE_CLASS: dict[str, SensorDeviceClass] = {
    "lux": SensorDeviceClass.ILLUMINANCE,
    "V": SensorDeviceClass.VOLTAGE,
    "A": SensorDeviceClass.CURRENT,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FibaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fibaro controller devices."""

    controller = entry.runtime_data
    entities: list[SensorEntity] = [
        FibaroSensor(device, MAIN_SENSOR_TYPES.get(device.type or ""), controller)
        for device in controller.fibaro_devices[Platform.SENSOR]
        # Some sensor devices do not have a value but report power or energy.
        # These sensors are added to the sensor list but need to be excluded
        # here as the FibaroSensor expects a value. One example is the
        # Qubino 3 phase power meter.
        if device.value.has_value
    ]

    entities.extend(
        FibaroAdditionalSensor(device, entity_description, controller)
        for platform in (
            Platform.BINARY_SENSOR,
            Platform.CLIMATE,
            Platform.COVER,
            Platform.LIGHT,
            Platform.LOCK,
            Platform.SENSOR,
            Platform.SWITCH,
        )
        for device in controller.fibaro_devices[platform]
        for entity_description in ADDITIONAL_SENSOR_TYPES
        if entity_description.key in device.properties
    )

    # Battery sensors are reported sometimes on main device and sometimes on child device
    # Ensure each device gets only one battery sensor
    battery_added: list[frozenset[tuple[str, str]]] = []
    sorted_devices = sorted(controller.get_all_devices(), key=lambda d: d.fibaro_id)
    for device in sorted_devices:
        device_info = controller.get_device_info(device)
        identifiers = device_info.identifiers
        if (
            device.has_battery_level
            and identifiers is not Undefined
            and identifiers not in battery_added
        ):
            battery_added.append(frozenset(identifiers))
            entities.append(
                FibaroBatterySensor(device, BATTERY_SENSOR_TYPE, controller)
            )

    async_add_entities(entities)


class FibaroSensor(FibaroEntity, SensorEntity):
    """Representation of a Fibaro Sensor."""

    def __init__(
        self,
        fibaro_device: DeviceModel,
        entity_description: SensorEntityDescription | None,
        controller: FibaroController,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(fibaro_device, controller)
        if entity_description is not None:
            self.entity_description = entity_description

        # Map unit if it was not defined in the entity description
        # or there is no entity description at all
        with suppress(KeyError, ValueError):
            if not self.native_unit_of_measurement and fibaro_device.unit:
                self._attr_native_unit_of_measurement = FIBARO_TO_HASS_UNIT.get(
                    fibaro_device.unit, fibaro_device.unit
                )

        if not self.device_class and fibaro_device.unit:
            self._attr_device_class = FIBARO_TO_HASS_DEVICE_CLASS.get(
                fibaro_device.unit
            )

        # If we cannot evaluate the device class, use name from fibaro as no meaningful
        # entity name can be generated.
        if not self.device_class:
            self._attr_name = fibaro_device.name

    @override
    def _async_update_data(self) -> None:
        """Update the state."""
        super()._async_update_data()
        with suppress(TypeError):
            self._attr_native_value = self.fibaro_device.value.float_value()


class FibaroAdditionalSensor(FibaroEntity, SensorEntity):
    """Representation of a Fibaro Additional Sensor."""

    def __init__(
        self,
        fibaro_device: DeviceModel,
        entity_description: SensorEntityDescription,
        controller: FibaroController,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(fibaro_device, controller, use_child_device_info=True)
        self.entity_description = entity_description

        # To differentiate additional sensors from main sensors they need
        # to get different ids
        self._attr_unique_id = f"{self._attr_unique_id}_{entity_description.key}"

    @override
    def _async_update_data(self) -> None:
        """Update the state."""
        super()._async_update_data()
        with suppress(KeyError, ValueError):
            self._attr_native_value = convert(
                self.fibaro_device.properties[self.entity_description.key],
                float,
            )


class FibaroBatterySensor(FibaroEntity, SensorEntity):
    """Representation of a Fibaro Battery Sensor."""

    def __init__(
        self,
        fibaro_device: DeviceModel,
        entity_description: SensorEntityDescription,
        controller: FibaroController,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(fibaro_device, controller)
        self.entity_description = entity_description

        # To differentiate additional sensors from main sensors they need
        # to get different unique id
        self._attr_unique_id = f"{self._attr_unique_id}_{entity_description.key}"

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the state attributes of the device."""
        return {"fibaro_id": self.fibaro_device.fibaro_id}

    @override
    def _async_update_data(self) -> None:
        """Update the state."""
        super()._async_update_data()
        try:
            self._attr_native_value = self.fibaro_device.battery_level
            self._attr_available = (
                not self.fibaro_device.has_dead or not self.fibaro_device.dead
            )
        except (TypeError, ValueError) as ex:
            self._attr_available = False
            _LOGGER.debug(
                "Value update for battery sensor %s failed: %s", self.entity_id, ex
            )
