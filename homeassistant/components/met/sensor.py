"""Sensor platform for the Met.no integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import MetDataUpdateCoordinator, MetWeatherConfigEntry, MetWeatherData

PARALLEL_UPDATES = 0


@dataclass(kw_only=True, frozen=True)
class MetSensorEntityDescription(SensorEntityDescription):
    """Describes a Met.no sensor entity."""

    value_fn: Callable[[MetWeatherData], StateType | datetime]


SENSOR_TYPES: tuple[MetSensorEntityDescription, ...] = (
    MetSensorEntityDescription(
        key="forecast_latitude",
        translation_key="forecast_latitude",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.latitude,
    ),
    MetSensorEntityDescription(
        key="forecast_longitude",
        translation_key="forecast_longitude",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.longitude,
    ),
    MetSensorEntityDescription(
        key="last_forecast_retrieval",
        translation_key="last_forecast_retrieval",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.last_retrieval,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MetWeatherConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Met.no sensors from a config entry."""
    coordinator = config_entry.runtime_data
    async_add_entities(
        MetSensor(coordinator, description) for description in SENSOR_TYPES
    )


class MetSensor(CoordinatorEntity[MetDataUpdateCoordinator], SensorEntity):
    """Representation of a Met.no sensor."""

    _attr_has_entity_name = True
    entity_description: MetSensorEntityDescription

    def __init__(
        self,
        coordinator: MetDataUpdateCoordinator,
        description: MetSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}-{description.key}"
        self._attr_device_info = coordinator.device_info

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the value of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
