"""Support for Binary Sensor entities of the Evohome integration."""

from dataclasses import dataclass
from typing import Final, override

import evohomeasync2 as evo
from evohomeasync2.const import SZ_FAULT_TYPE, FaultType

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import EvoConfigEntry, EvoLocationCoordinator
from .entity import evo_device_info, is_valid_zone
from .helpers import unique_zone_id

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class EvoBatterySensorDescription(BinarySensorEntityDescription):
    """Describes a low battery sensor of an evohome zone or DHW."""

    device_class: BinarySensorDeviceClass = BinarySensorDeviceClass.BATTERY
    entity_category: EntityCategory = EntityCategory.DIAGNOSTIC
    fault_type: FaultType


# there is no known low battery fault for a controller
ZONE_BATTERY_SENSORS: Final = (
    EvoBatterySensorDescription(
        key="actuator_battery",
        translation_key="actuator_battery",
        fault_type=FaultType.ZON_A_LB,
    ),
    EvoBatterySensorDescription(
        key="sensor_battery",
        translation_key="sensor_battery",
        fault_type=FaultType.ZON_S_LB,
    ),
)
DHW_BATTERY_SENSOR: Final = EvoBatterySensorDescription(
    key="sensor_battery",
    translation_key="sensor_battery",
    fault_type=FaultType.DHW_S_LB,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EvoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor platform for Evohome."""

    entities: list[EvoBatterySensor] = []

    for coordinator in entry.runtime_data.locations:
        tcs = coordinator.tcs

        entities.extend(
            EvoBatterySensor(coordinator, z, unique_zone_id(z), description)
            for z in tcs.zones
            if is_valid_zone(z)
            for description in ZONE_BATTERY_SENSORS
        )
        if tcs.hotwater:
            entities.append(
                EvoBatterySensor(
                    coordinator, tcs.hotwater, tcs.hotwater.id, DHW_BATTERY_SENSOR
                )
            )

    async_add_entities(entities)


class EvoBatterySensor(CoordinatorEntity[EvoLocationCoordinator], BinarySensorEntity):
    """Low battery sensor for the actuator or the sensor of a zone or DHW."""

    _attr_has_entity_name = True

    entity_description: EvoBatterySensorDescription

    def __init__(
        self,
        coordinator: EvoLocationCoordinator,
        evo_device: evo.HotWater | evo.Zone,
        evo_id: str,
        description: EvoBatterySensorDescription,
    ) -> None:
        """Initialize an Evohome battery sensor."""
        super().__init__(coordinator, context=evo_device.id)

        self.entity_description = description
        self._evo_device = evo_device

        self._attr_device_info = evo_device_info(coordinator, evo_device)
        self._attr_unique_id = f"{evo_id}_{description.key}"

    @property
    @override
    def is_on(self) -> bool:
        """Return True if there is an active low battery fault."""
        return any(
            fault[SZ_FAULT_TYPE] == self.entity_description.fault_type
            for fault in self._evo_device.active_faults
        )
