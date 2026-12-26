"""Sensor platform for eGauge energy monitors."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, override

from egauge_async.json.models import RegisterInfo, RegisterType

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    CONF_INVERT_BASELINES,
    CONF_INVERT_REGISTERS,
    INVERT_BASELINE_COUNTER,
    INVERT_BASELINE_SINCE,
)
from .coordinator import EgaugeConfigEntry, EgaugeData, EgaugeDataCoordinator
from .entity import EgaugeEntity


@dataclass(frozen=True, kw_only=True)
class EgaugeSensorEntityDescription(SensorEntityDescription):
    """Extended sensor description for eGauge sensors."""

    native_value_fn: Callable[[EgaugeData, str], float]
    available_fn: Callable[[EgaugeData, str], bool]
    supported_fn: Callable[[RegisterInfo], bool]
    # Inversion is meant for eGauge registers that read negative values.
    invertible: bool = False


SENSORS: tuple[EgaugeSensorEntityDescription, ...] = (
    EgaugeSensorEntityDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_value_fn=lambda data, register: data.measurements[register],
        available_fn=lambda data, register: register in data.measurements,
        supported_fn=lambda register_info: register_info.type == RegisterType.POWER,
        invertible=True,
    ),
    EgaugeSensorEntityDescription(
        key="energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.JOULE,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        native_value_fn=lambda data, register: data.counters[register],
        available_fn=lambda data, register: register in data.counters,
        supported_fn=lambda register_info: register_info.type == RegisterType.POWER,
        invertible=True,
    ),
    EgaugeSensorEntityDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        native_value_fn=lambda data, register: data.measurements[register],
        available_fn=lambda data, register: register in data.measurements,
        supported_fn=(lambda register_info: register_info.type == RegisterType.VOLTAGE),
    ),
    EgaugeSensorEntityDescription(
        key="current",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        native_value_fn=lambda data, register: data.measurements[register],
        available_fn=lambda data, register: register in data.measurements,
        supported_fn=(lambda register_info: register_info.type == RegisterType.CURRENT),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EgaugeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up eGauge sensor platform."""
    coordinator = entry.runtime_data
    inverted = entry.options.get(CONF_INVERT_REGISTERS, [])
    baselines = entry.options.get(CONF_INVERT_BASELINES, {})
    entities: list[EgaugeSensor] = []
    for sensor in SENSORS:
        for register_name, register_info in coordinator.data.register_info.items():
            if not sensor.supported_fn(register_info):
                continue
            if not (sensor.invertible and register_name in inverted):
                entities.append(EgaugeSensor(coordinator, register_name, sensor))
            elif sensor.state_class is SensorStateClass.TOTAL_INCREASING:
                entities.append(
                    EgaugeInvertedTotalSensor(
                        coordinator, register_name, sensor, baselines[register_name]
                    )
                )
            else:
                entities.append(
                    EgaugeSensor(coordinator, register_name, sensor, negate=True)
                )
    async_add_entities(entities)


class EgaugeSensor(EgaugeEntity, SensorEntity):
    """Generic sensor entity using entity description pattern."""

    entity_description: EgaugeSensorEntityDescription

    def __init__(
        self,
        coordinator: EgaugeDataCoordinator,
        register_name: str,
        description: EgaugeSensorEntityDescription,
        *,
        negate: bool = False,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, register_name)
        self._register_name = register_name
        self.entity_description = description
        self._negate = negate
        self._attr_unique_id = (
            f"{coordinator.serial_number}_{register_name}_{description.key}"
        )

    @property
    @override
    def native_value(self) -> float:
        """Return the sensor value using the description's value function."""
        value = self.entity_description.native_value_fn(
            self.coordinator.data, self._register_name
        )
        return -value if self._negate else value

    @property
    @override
    def available(self) -> bool:
        """Return true if the corresponding register is available."""
        return super().available and self.entity_description.available_fn(
            self.coordinator.data, self._register_name
        )


class EgaugeInvertedTotalSensor(EgaugeSensor):
    """A register's total counted from when the register was inverted.

    Negating a counter gives a negative total wherever the counter is
    positive, and the original sensor's statistics hold the readings from
    before inversion. This is a separate sensor, with its own statistics.
    It is a signed total, so a net register's export subtracts, and its
    last_reset starts a new cycle at 0 each time the register is inverted.
    """

    _attr_state_class = SensorStateClass.TOTAL

    def __init__(
        self,
        coordinator: EgaugeDataCoordinator,
        register_name: str,
        description: EgaugeSensorEntityDescription,
        baseline: Mapping[str, Any],
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, register_name, description)
        self._attr_unique_id = f"{self._attr_unique_id}_inverted"
        self._attr_translation_key = f"{description.key}_inverted"
        self._baseline: float = baseline[INVERT_BASELINE_COUNTER]
        self._attr_last_reset = dt_util.parse_datetime(baseline[INVERT_BASELINE_SINCE])

    @property
    @override
    def native_value(self) -> float:
        """Return the energy used since the register was inverted."""
        return self._baseline - self.entity_description.native_value_fn(
            self.coordinator.data, self._register_name
        )
