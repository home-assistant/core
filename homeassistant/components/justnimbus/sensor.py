"""Support for the JustNimbus platform."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

import justnimbus

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import (
    JustNimbusBaseCoordinator,
    JustNimbusConfigEntry,
    JustNimbusLocalCoordinator,
    JustNimbusModelData,
)
from .entity import JustNimbusEntity


@dataclass(frozen=True, kw_only=True)
class JustNimbusSensorEntityDescription[_DataT: JustNimbusModelData](
    SensorEntityDescription
):
    """Describes JustNimbus sensor entity."""

    value_fn: Callable[[_DataT], StateType]


CLOUD_SENSOR_TYPES: tuple[
    JustNimbusSensorEntityDescription[justnimbus.JustNimbusModel], ...
] = (
    JustNimbusSensorEntityDescription(
        key="pump_pressure",
        translation_key="pump_pressure",
        native_unit_of_measurement=UnitOfPressure.BAR,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.pump_pressure,
    ),
    JustNimbusSensorEntityDescription(
        key="reservoir_temp",
        translation_key="reservoir_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.reservoir_temp,
    ),
    JustNimbusSensorEntityDescription(
        key="reservoir_content",
        translation_key="reservoir_content",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.reservoir_content,
    ),
    JustNimbusSensorEntityDescription(
        key="water_saved",
        translation_key="water_saved",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.water_saved,
    ),
    JustNimbusSensorEntityDescription(
        key="water_used",
        translation_key="water_used",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.water_used,
    ),
    JustNimbusSensorEntityDescription(
        key="reservoir_capacity",
        translation_key="reservoir_capacity",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.reservoir_capacity,
    ),
    JustNimbusSensorEntityDescription(
        key="pump_type",
        translation_key="pump_type",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.pump_type,
    ),
)

LOCAL_SENSOR_TYPES: tuple[
    JustNimbusSensorEntityDescription[justnimbus.JustNimbusLocalModel], ...
] = (
    JustNimbusSensorEntityDescription(
        key="waterflow_out",
        translation_key="waterflow_out",
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.waterflow_out,
    ),
    JustNimbusSensorEntityDescription(
        key="waterflow_in",
        translation_key="waterflow_in",
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.waterflow_in,
    ),
    JustNimbusSensorEntityDescription(
        key="water_temp",
        translation_key="water_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.water_temp,
    ),
    JustNimbusSensorEntityDescription(
        key="water_pressure",
        translation_key="water_pressure",
        native_unit_of_measurement=UnitOfPressure.BAR,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.water_pressure,
    ),
    JustNimbusSensorEntityDescription(
        key="water_height",
        translation_key="water_height",
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.water_height,
    ),
    JustNimbusSensorEntityDescription(
        key="water_volume",
        translation_key="water_volume",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.VOLUME_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.water_volume,
    ),
    JustNimbusSensorEntityDescription(
        key="water_used_hour",
        translation_key="water_used_hour",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        value_fn=lambda data: data.water_used_hour,
    ),
    JustNimbusSensorEntityDescription(
        key="water_used_24h",
        translation_key="water_used_24h",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        value_fn=lambda data: data.water_used_24h,
    ),
    JustNimbusSensorEntityDescription(
        key="water_used_total",
        translation_key="water_used_total",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: data.water_used_total,
    ),
    JustNimbusSensorEntityDescription(
        key="water_added_hour",
        translation_key="water_added_hour",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        value_fn=lambda data: data.water_added_hour,
    ),
    JustNimbusSensorEntityDescription(
        key="water_added_24h",
        translation_key="water_added_24h",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        value_fn=lambda data: data.water_added_24h,
    ),
    JustNimbusSensorEntityDescription(
        key="water_added_total",
        translation_key="water_added_total",
        native_unit_of_measurement=UnitOfVolume.LITERS,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: data.water_added_total,
    ),
    JustNimbusSensorEntityDescription(
        key="pump_starts_hour",
        translation_key="pump_starts_hour",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.pump_starts_hour,
    ),
    JustNimbusSensorEntityDescription(
        key="pump_starts_24h",
        translation_key="pump_starts_24h",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.pump_starts_24h,
    ),
    JustNimbusSensorEntityDescription(
        key="pump_starts_total",
        translation_key="pump_starts_total",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.pump_starts_total,
    ),
    JustNimbusSensorEntityDescription(
        key="pump_total_minutes",
        translation_key="pump_total_minutes",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.pump_total_minutes,
    ),
    JustNimbusSensorEntityDescription(
        key="system_status",
        translation_key="system_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.system_status,
    ),
    JustNimbusSensorEntityDescription(
        key="system_mode",
        translation_key="system_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.system_mode,
    ),
    JustNimbusSensorEntityDescription(
        key="system_error",
        translation_key="system_error",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.system_error,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JustNimbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the JustNimbus sensor."""
    coordinator = entry.runtime_data
    if isinstance(coordinator, JustNimbusLocalCoordinator):
        async_add_entities(
            JustNimbusSensor(description=description, coordinator=coordinator)
            for description in LOCAL_SENSOR_TYPES
        )
    else:
        async_add_entities(
            JustNimbusSensor(description=description, coordinator=coordinator)
            for description in CLOUD_SENSOR_TYPES
        )


class JustNimbusSensor[_DataT: JustNimbusModelData](
    JustNimbusEntity[_DataT], SensorEntity
):
    """Implementation of the JustNimbus sensor."""

    entity_description: JustNimbusSensorEntityDescription[_DataT]

    def __init__(
        self,
        *,
        description: JustNimbusSensorEntityDescription[_DataT],
        coordinator: JustNimbusBaseCoordinator[_DataT],
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.device_id}_{description.key}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return sensor state."""
        return self.entity_description.value_fn(self.coordinator.data)
