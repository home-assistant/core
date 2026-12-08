"""The Flexit Nordic (BACnet) integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

import flexit_bacnet
from flexit_bacnet import FlexitBACnet

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import FlexitConfigEntry, FlexitCoordinator
from .entity import FlexitEntity


@dataclass(kw_only=True, frozen=True)
class FlexitSensorEntityDescription(SensorEntityDescription):
    """Describes a Flexit sensor entity."""

    value_fn: Callable[[FlexitBACnet], StateType]
    exists_fn: Callable[[FlexitBACnet], bool] = lambda _: True


PLANT_STATES: dict[int, str] = {
    flexit_bacnet.PLANT_STATE_NORMAL_OPERATION: "normal_operation",
    flexit_bacnet.PLANT_STATE_DEICING_EXHAUST_TEMPERATURE: "deicing_exhaust_temperature",
    flexit_bacnet.PLANT_STATE_DEICING_ERC: "deicing_heat_exchanger",
    flexit_bacnet.PLANT_STATE_AIR_QUALITY_CONTROL: "air_quality_control",
    flexit_bacnet.PLANT_STATE_DEHUMIDIFICATION_PID_CONTROL: "dehumidification_setpoint",
    flexit_bacnet.PLANT_STATE_DEHUMIDIFICATION_SLOPE_CONTROL: "dehumidification_slope",
    flexit_bacnet.PLANT_STATE_FREE_COOLING: "free_cooling",
    flexit_bacnet.PLANT_STATE_DEICING_FAN: "deicing_fan",
    flexit_bacnet.PLANT_STATE_PLANT_SHUTDOWN: "shutdown",
    flexit_bacnet.PLANT_STATE_PLANT_STARTUP: "startup",
    flexit_bacnet.PLANT_STATE_MAINTENANCE_SHUTDOWN: "maintenance_shutdown",
    flexit_bacnet.PLANT_STATE_A_ALARM_PROTECTION: "alarm_protection",
    flexit_bacnet.PLANT_STATE_FROST_WATER: "frost_water",
    flexit_bacnet.PLANT_STATE_POWER_UP_CONTROLLER: "power_up",
    flexit_bacnet.PLANT_STATE_SMOKE_EXTRACT_SUPPLY_EXHAUST: "smoke_extract_supply_exhaust",
    flexit_bacnet.PLANT_STATE_SMOKE_EXTRACT_EXHAUST: "smoke_extract_exhaust",
    flexit_bacnet.PLANT_STATE_SMOKE_EXTRACT_SUPPLY: "smoke_extract_supply",
    flexit_bacnet.PLANT_STATE_EMERGENCY_OFF: "emergency_off",
}

PLANT_OPERATING_MODES: dict[int, str] = {
    flexit_bacnet.PLANT_OPERATING_MODE_OFF: "off",
    flexit_bacnet.PLANT_OPERATING_MODE_PROTECTION: "protection",
    flexit_bacnet.PLANT_OPERATING_MODE_ECONOMY: "economy",
    flexit_bacnet.PLANT_OPERATING_MODE_PRE_COMFORT: "pre_comfort",
    flexit_bacnet.PLANT_OPERATING_MODE_COMFORT: "comfort",
    flexit_bacnet.PLANT_OPERATING_MODE_WARM_UP: "warm_up",
    flexit_bacnet.PLANT_OPERATING_MODE_COOL_DOWN: "cool_down",
    flexit_bacnet.PLANT_OPERATING_MODE_ROOM_LOW_TEMPERATURE_PROTECTION: "room_low_temperature_protection",
    flexit_bacnet.PLANT_OPERATING_MODE_CONDENSATION_OVERFLOW_PROTECTION: "condensation_overflow_protection",
    flexit_bacnet.PLANT_OPERATING_MODE_FREE_COOLING: "free_cooling",
    flexit_bacnet.PLANT_OPERATING_MODE_NIGHT_COOLING: "night_cooling",
    flexit_bacnet.PLANT_OPERATING_MODE_VENTILATION: "ventilation",
    flexit_bacnet.PLANT_OPERATING_MODE_EQUIPMENT_TEMPERATURE_PROTECTION: "equipment_temperature_protection",
    flexit_bacnet.PLANT_OPERATING_MODE_AIR_VOLUME_FLOW_OFF: "air_volume_flow_off",
    flexit_bacnet.PLANT_OPERATING_MODE_SMOKE_EXTRACTION_POSITIVE_PRESSURE: "smoke_extraction_positive_pressure",
    flexit_bacnet.PLANT_OPERATING_MODE_SMOKE_EXTRACTION_NEGATIVE_PRESSURE: "smoke_extraction_negative_pressure",
    flexit_bacnet.PLANT_OPERATING_MODE_PURGE: "purge",
}


def _enum_value(value: int | None, states: dict[int, str]) -> str | None:
    """Return the option for a multi-state value, None for unknown values."""
    if value is None:
        return None
    return states.get(value)


SENSOR_TYPES: tuple[FlexitSensorEntityDescription, ...] = (
    FlexitSensorEntityDescription(
        key="outside_air_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        translation_key="outside_air_temperature",
        value_fn=lambda data: data.outside_air_temperature,
    ),
    FlexitSensorEntityDescription(
        key="supply_air_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        translation_key="supply_air_temperature",
        value_fn=lambda data: data.supply_air_temperature,
    ),
    FlexitSensorEntityDescription(
        key="exhaust_air_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        translation_key="exhaust_air_temperature",
        value_fn=lambda data: data.exhaust_air_temperature,
    ),
    FlexitSensorEntityDescription(
        key="extract_air_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        translation_key="extract_air_temperature",
        value_fn=lambda data: data.extract_air_temperature,
    ),
    FlexitSensorEntityDescription(
        key="extract_air_humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        translation_key="extract_air_humidity",
        value_fn=lambda data: data.extract_air_humidity,
        # Units without a humidity sensor report None or 0.
        exists_fn=lambda data: (
            (humidity := data.extract_air_humidity) is not None and humidity > 0
        ),
    ),
    FlexitSensorEntityDescription(
        key="room_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        translation_key="room_temperature",
        value_fn=lambda data: data.room_temperature,
    ),
    FlexitSensorEntityDescription(
        key="fireplace_ventilation_remaining_duration",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        translation_key="fireplace_ventilation_remaining_duration",
        value_fn=lambda data: data.fireplace_ventilation_remaining_duration,
        suggested_display_precision=0,
    ),
    FlexitSensorEntityDescription(
        key="rapid_ventilation_remaining_duration",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        translation_key="rapid_ventilation_remaining_duration",
        value_fn=lambda data: data.rapid_ventilation_remaining_duration,
        suggested_display_precision=0,
    ),
    FlexitSensorEntityDescription(
        key="supply_air_fan_control_signal",
        state_class=SensorStateClass.MEASUREMENT,
        translation_key="supply_air_fan_control_signal",
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.supply_air_fan_control_signal,
    ),
    FlexitSensorEntityDescription(
        key="supply_air_fan_rpm",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        translation_key="supply_air_fan_rpm",
        value_fn=lambda data: data.supply_air_fan_rpm,
    ),
    FlexitSensorEntityDescription(
        key="exhaust_air_fan_control_signal",
        state_class=SensorStateClass.MEASUREMENT,
        translation_key="exhaust_air_fan_control_signal",
        value_fn=lambda data: data.exhaust_air_fan_control_signal,
        native_unit_of_measurement=PERCENTAGE,
    ),
    FlexitSensorEntityDescription(
        key="exhaust_air_fan_rpm",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        translation_key="exhaust_air_fan_rpm",
        value_fn=lambda data: data.exhaust_air_fan_rpm,
    ),
    FlexitSensorEntityDescription(
        key="electric_heater_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        translation_key="electric_heater_power",
        value_fn=lambda data: data.electric_heater_power,
        suggested_display_precision=3,
    ),
    FlexitSensorEntityDescription(
        key="air_filter_operating_time",
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        native_unit_of_measurement=UnitOfTime.HOURS,
        translation_key="air_filter_operating_time",
        value_fn=lambda data: data.air_filter_operating_time,
    ),
    FlexitSensorEntityDescription(
        key="heat_exchanger_efficiency",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        translation_key="heat_exchanger_efficiency",
        value_fn=lambda data: data.heat_exchanger_efficiency,
    ),
    FlexitSensorEntityDescription(
        key="heat_exchanger_speed",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        translation_key="heat_exchanger_speed",
        value_fn=lambda data: data.heat_exchanger_speed,
    ),
    FlexitSensorEntityDescription(
        key="plant_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(PLANT_STATES.values()),
        translation_key="plant_state",
        value_fn=lambda data: _enum_value(data.plant_state, PLANT_STATES),
        exists_fn=lambda data: data.plant_state is not None,
    ),
    FlexitSensorEntityDescription(
        key="plant_operating_mode",
        device_class=SensorDeviceClass.ENUM,
        options=list(PLANT_OPERATING_MODES.values()),
        translation_key="plant_operating_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: _enum_value(
            data.plant_operating_mode, PLANT_OPERATING_MODES
        ),
        exists_fn=lambda data: data.plant_operating_mode is not None,
    ),
    FlexitSensorEntityDescription(
        key="dehumidification_fan_control",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        translation_key="dehumidification_fan_control",
        value_fn=lambda data: data.dehumidification_fan_control,
        exists_fn=lambda data: data.dehumidification_fan_control is not None,
    ),
    FlexitSensorEntityDescription(
        key="humidity_setpoint",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        translation_key="humidity_setpoint",
        value_fn=lambda data: data.humidity_setpoint_present,
        exists_fn=lambda data: data.humidity_setpoint_present is not None,
    ),
    FlexitSensorEntityDescription(
        key="dehumidification_slope",
        state_class=SensorStateClass.MEASUREMENT,
        translation_key="dehumidification_slope",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.dehumidification_slope,
        exists_fn=lambda data: data.dehumidification_slope is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FlexitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Flexit (bacnet) sensor from a config entry."""
    coordinator = config_entry.runtime_data

    async_add_entities(
        FlexitSensor(coordinator, description)
        for description in SENSOR_TYPES
        if description.exists_fn(coordinator.data)
    )


# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


class FlexitSensor(FlexitEntity, SensorEntity):
    """Representation of a Flexit (bacnet) Sensor."""

    entity_description: FlexitSensorEntityDescription

    def __init__(
        self,
        coordinator: FlexitCoordinator,
        entity_description: FlexitSensorEntityDescription,
    ) -> None:
        """Initialize Flexit (bacnet) sensor."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self._attr_unique_id = (
            f"{coordinator.device.serial_number}-{entity_description.key}"
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return value of sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
