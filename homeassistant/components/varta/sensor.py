"""Sensor platform for VARTA."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from pyvartapulseneo import ModbusData, State

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfApparentPower,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfReactivePower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import VartaConfigEntry
from .entity import VartaEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VartaSensorEntityDescription(SensorEntityDescription):
    """Describes a VARTA sensor."""

    value_fn: Callable[[ModbusData], StateType]


def _power(key: str, **kwargs: Any) -> VartaSensorEntityDescription:
    return VartaSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        **kwargs,
    )


def _stored_energy(key: str, **kwargs: Any) -> VartaSensorEntityDescription:
    return VartaSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        **kwargs,
    )


SENSORS: tuple[VartaSensorEntityDescription, ...] = (
    VartaSensorEntityDescription(
        key="soc",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.soc,
    ),
    _power("battery_power", value_fn=lambda data: data.active_power),
    _power("charge_power", value_fn=lambda data: data.charge_power),
    _power("discharge_power", value_fn=lambda data: data.discharge_power),
    _power("grid_power", value_fn=lambda data: data.grid_power),
    _power(
        "pv_power",
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.pv_power,
    ),
    _power(
        "available_charge_power",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.available_charge_power,
    ),
    _power(
        "available_discharge_power",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.available_discharge_power,
    ),
    VartaSensorEntityDescription(
        key="apparent_power",
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.apparent_power,
    ),
    VartaSensorEntityDescription(
        key="reactive_power",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.reactive_power,
    ),
    VartaSensorEntityDescription(
        key="state",
        translation_key="state",
        device_class=SensorDeviceClass.ENUM,
        options=[state.value for state in State],
        value_fn=lambda data: data.state,
    ),
    _stored_energy(
        "usable_discharge_energy",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.usable_discharge_energy,
    ),
    _stored_energy(
        "usable_charge_energy",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.usable_charge_energy,
    ),
    _stored_energy(
        "capacity",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.capacity,
    ),
    VartaSensorEntityDescription(
        key="grid_frequency",
        translation_key="grid_frequency",
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.grid_frequency,
    ),
    VartaSensorEntityDescription(
        key="battery_modules",
        translation_key="battery_modules",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.battery_modules,
    ),
    VartaSensorEntityDescription(
        key="error_code",
        translation_key="error_code",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.error_code,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VartaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up VARTA sensors."""
    async_add_entities(
        VartaSensor(entry.runtime_data, description) for description in SENSORS
    )


class VartaSensor(VartaEntity, SensorEntity):
    """A VARTA sensor."""

    entity_description: VartaSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)
