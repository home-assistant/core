"""Read-only sensors for Pironman 5."""

from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PironmanConfigEntry, PironmanCoordinator
from .helpers import measurement

PARALLEL_UPDATES = 0

SENSORS = (
    SensorEntityDescription(
        key="cpu_temperature",
        translation_key="cpu_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="cpu_percent",
        translation_key="cpu_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="memory_percent",
        translation_key="memory_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PironmanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Pironman sensors."""
    async_add_entities(
        PironmanSensor(entry.runtime_data, description) for description in SENSORS
    )


class PironmanSensor(CoordinatorEntity[PironmanCoordinator], SensorEntity):
    """Represent a read-only Pironman sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: PironmanCoordinator,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)

        self.entity_description = description

        identity = coordinator.config_entry.unique_id

        self._attr_unique_id = f"{identity}_{description.key}"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(identity))},
            manufacturer="SunFounder",
            name=coordinator.config_entry.title,
        )

    @property
    @override
    def native_value(self) -> float | int | None:
        """Return the latest sensor measurement."""
        value = self.coordinator.data.get(self.entity_description.key)

        return measurement(value)
