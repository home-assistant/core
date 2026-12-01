"""Sensor platform of the WAVIoT HOME integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from aiowaviot_home import (
    EVSE_STATE_KEYS,
    HW_TYPE_LADOGA,
    HW_TYPE_PHOBOS,
    HW_TYPE_WALLHUB,
    HW_TYPE_WBOX,
    WaviotDevice,
    evse_state_key,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import WaviotConfigEntry, WaviotCoordinator
from .entity import WaviotEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class WaviotSensorEntityDescription(SensorEntityDescription):
    """Describes a WAVIoT HOME sensor."""

    kind: str
    three_phase_only: bool = False
    three_phase_translation_key: str | None = None
    value_fn: Callable[[dict[str, Any]], StateType] | None = None


def _phase_descriptions(
    keys: tuple[str, str, str],
    *,
    device_class: SensorDeviceClass,
    unit: str,
) -> list[WaviotSensorEntityDescription]:
    """Describe a per-phase measurement: phase A is plain, B and C are three-phase only."""
    descriptions = []
    for phase, key in zip("abc", keys, strict=True):
        descriptions.append(
            WaviotSensorEntityDescription(
                key=key,
                kind=HW_TYPE_PHOBOS,
                device_class=device_class,
                native_unit_of_measurement=unit,
                state_class=SensorStateClass.MEASUREMENT,
                three_phase_only=phase != "a",
                translation_key=f"{device_class.value}_phase_{phase}"
                if phase != "a"
                else None,
                three_phase_translation_key=f"{device_class.value}_phase_a"
                if phase == "a"
                else None,
            )
        )
    return descriptions


SENSORS: tuple[WaviotSensorEntityDescription, ...] = (
    WaviotSensorEntityDescription(
        key="meter",
        kind=HW_TYPE_PHOBOS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    *_phase_descriptions(
        ("voltage", "voltage_b", "voltage_c"),
        device_class=SensorDeviceClass.VOLTAGE,
        unit=UnitOfElectricPotential.VOLT,
    ),
    *_phase_descriptions(
        ("amperage", "amperage_b", "amperage_c"),
        device_class=SensorDeviceClass.CURRENT,
        unit=UnitOfElectricCurrent.AMPERE,
    ),
    *_phase_descriptions(
        ("power", "power_b", "power_c"),
        device_class=SensorDeviceClass.POWER,
        unit=UnitOfPower.WATT,
    ),
    WaviotSensorEntityDescription(
        key="power",
        kind=HW_TYPE_WBOX,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    WaviotSensorEntityDescription(
        key="meter",
        kind=HW_TYPE_WBOX,
        translation_key="session_energy",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        # The counter restarts with every charging session.
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    WaviotSensorEntityDescription(
        key="evse_status",
        kind=HW_TYPE_WBOX,
        translation_key="charger_state",
        device_class=SensorDeviceClass.ENUM,
        options=[*dict.fromkeys([*EVSE_STATE_KEYS.values(), "unknown"])],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda status: evse_state_key(status["state"]),
    ),
    WaviotSensorEntityDescription(
        key="temperature",
        kind=HW_TYPE_WALLHUB,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    WaviotSensorEntityDescription(
        key="humidity",
        kind=HW_TYPE_WALLHUB,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    WaviotSensorEntityDescription(
        key="voltage",
        kind=HW_TYPE_LADOGA,
        translation_key="battery_voltage",
        suggested_display_precision=2,
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaviotConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the WAVIoT HOME sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        WaviotSensor(coordinator, device, description)
        for device in coordinator.devices
        for description in SENSORS
        if description.kind == device.kind
        and (device.three_phase or not description.three_phase_only)
    )


class WaviotSensor(WaviotEntity, SensorEntity):
    """A sensor of a WAVIoT HOME device."""

    entity_description: WaviotSensorEntityDescription

    def __init__(
        self,
        coordinator: WaviotCoordinator,
        device: WaviotDevice,
        description: WaviotSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device)
        self.entity_description = description
        self._attr_unique_id = f"{device.modem_id}_{description.key}"
        if device.three_phase and description.three_phase_translation_key:
            self._attr_translation_key = description.three_phase_translation_key

    @property
    @override
    def native_value(self) -> StateType:
        """Return the sensor value."""
        status = self.coordinator.data[self.device.modem_id]
        if self.entity_description.value_fn is not None:
            return self.entity_description.value_fn(status)
        return status.get(self.entity_description.key)
