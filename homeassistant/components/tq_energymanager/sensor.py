"""Platform for TQ Energy Manager sensors."""

from typing import override

from tqenergymanager300.tqenergymanager300 import (
    TQDATA_ACTIVE_ENERGY_FEEDIN,
    TQDATA_ACTIVE_ENERGY_PURCHASE,
    TQDATA_ACTIVE_POWER_FEEDIN,
    TQDATA_ACTIVE_POWER_PURCHASE,
    TQDATA_SUPPLY_FREQUENCY,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfFrequency, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_SERIALNUMBER, DOMAIN
from .coordinator import TqEnergyManagerConfigEntry, TqEnergyManagerCoordinator

PARALLEL_UPDATES = 0

SENSOR_TYPES: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key=TQDATA_ACTIVE_POWER_PURCHASE,
        translation_key=TQDATA_ACTIVE_POWER_PURCHASE,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key=TQDATA_ACTIVE_ENERGY_PURCHASE,
        translation_key=TQDATA_ACTIVE_ENERGY_PURCHASE,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key=TQDATA_ACTIVE_POWER_FEEDIN,
        translation_key=TQDATA_ACTIVE_POWER_FEEDIN,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key=TQDATA_ACTIVE_ENERGY_FEEDIN,
        translation_key=TQDATA_ACTIVE_ENERGY_FEEDIN,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key=TQDATA_SUPPLY_FREQUENCY,
        translation_key=TQDATA_SUPPLY_FREQUENCY,
        device_class=SensorDeviceClass.FREQUENCY,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TqEnergyManagerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    coordinator = entry.runtime_data
    async_add_entities(
        EnergyMeterSensor(coordinator, description, entry.data[CONF_SERIALNUMBER])
        for description in SENSOR_TYPES
    )


class EnergyMeterSensor(CoordinatorEntity[TqEnergyManagerCoordinator], SensorEntity):
    """Representation of a Energy Manager data Sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TqEnergyManagerCoordinator,
        description: SensorEntityDescription,
        device_serial: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{device_serial}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_serial)},
            manufacturer="TQ-Automation",
            model="Energy Manager 300",
            name="Energy Manager 300",
            serial_number=device_serial,
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.coordinator.data[self.entity_description.key]
