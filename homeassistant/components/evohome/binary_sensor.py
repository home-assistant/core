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

LOST_PARENT_FAULTS: Final = frozenset({FaultType.GWY_X_CL, FaultType.TCS_X_CL})


@dataclass(frozen=True, kw_only=True)
class EvoBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a binary sensor that follows a fault of an evohome device."""

    fault_type: FaultType
    # the state is unknown while there is any of these
    parent_faults: frozenset[FaultType] = frozenset()


# there is no known low battery fault for a controller
CONTROLLER_SENSORS: Final = (
    EvoBinarySensorDescription(
        key="gateway_connection",
        translation_key="gateway_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.GWY_X_CL,
    ),
    EvoBinarySensorDescription(
        key="controller_connection",
        translation_key="controller_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.TCS_X_CL,
        parent_faults=frozenset({FaultType.GWY_X_CL}),
    ),
    EvoBinarySensorDescription(
        key="boiler_connection",
        translation_key="boiler_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.SYS_B_CL,
        parent_faults=LOST_PARENT_FAULTS,
    ),
    EvoBinarySensorDescription(
        key="ch_valve_connection",
        translation_key="ch_valve_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.SYS_C_CL,
        parent_faults=LOST_PARENT_FAULTS,
    ),
)
ZONE_SENSORS: Final = (
    EvoBinarySensorDescription(
        key="actuator_battery",
        translation_key="actuator_battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        fault_type=FaultType.ZON_A_LB,
    ),
    EvoBinarySensorDescription(
        key="sensor_battery",
        translation_key="sensor_battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        fault_type=FaultType.ZON_S_LB,
    ),
    EvoBinarySensorDescription(
        key="actuator_connection",
        translation_key="actuator_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.ZON_A_CL,
        parent_faults=LOST_PARENT_FAULTS,
    ),
    EvoBinarySensorDescription(
        key="sensor_connection",
        translation_key="sensor_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.ZON_S_CL,
        parent_faults=LOST_PARENT_FAULTS,
    ),
)
DHW_SENSORS: Final = (
    EvoBinarySensorDescription(
        key="sensor_battery",
        translation_key="sensor_battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        fault_type=FaultType.DHW_S_LB,
    ),
    EvoBinarySensorDescription(
        key="actuator_connection",
        translation_key="actuator_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.DHW_A_CL,
        parent_faults=LOST_PARENT_FAULTS,
    ),
    EvoBinarySensorDescription(
        key="sensor_connection",
        translation_key="sensor_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        fault_type=FaultType.DHW_S_CL,
        parent_faults=LOST_PARENT_FAULTS,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EvoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor platform for Evohome."""

    entities: list[EvoBinarySensor] = []

    for coordinator in entry.runtime_data.locations:
        tcs = coordinator.tcs

        entities.extend(
            EvoBinarySensor(coordinator, tcs, description)
            for description in CONTROLLER_SENSORS
        )
        entities.extend(
            EvoBinarySensor(coordinator, z, description)
            for z in tcs.zones
            if is_valid_zone(z)
            for description in ZONE_SENSORS
        )
        if tcs.hotwater:
            entities.extend(
                EvoBinarySensor(coordinator, tcs.hotwater, description)
                for description in DHW_SENSORS
            )

    async_add_entities(entities)


class EvoBinarySensor(CoordinatorEntity[EvoLocationCoordinator], BinarySensorEntity):
    """Binary sensor that follows a fault of an evohome device."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    entity_description: EvoBinarySensorDescription

    def __init__(
        self,
        coordinator: EvoLocationCoordinator,
        evo_device: evo.ControlSystem | evo.HotWater | evo.Zone,
        description: EvoBinarySensorDescription,
    ) -> None:
        """Initialize an Evohome binary sensor."""
        super().__init__(coordinator, context=evo_device.id)

        self.entity_description = description
        self._evo_device = evo_device

        self._attr_device_info = evo_device_info(coordinator, evo_device)
        evo_id = (
            unique_zone_id(evo_device)
            if isinstance(evo_device, evo.Zone)
            else evo_device.id
        )
        self._attr_unique_id = f"{evo_id}_{description.key}"

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state of the battery/connection, or None if it can't be known."""
        tcs = self.coordinator.tcs
        faults = {
            fault[SZ_FAULT_TYPE]
            for device in (tcs.gateway, tcs, self._evo_device)
            for fault in device.active_faults
        }

        # the vendor's API keeps serving the last known faults of the children
        if not self.entity_description.parent_faults.isdisjoint(faults):
            return None

        has_fault = self.entity_description.fault_type in faults
        if self.device_class is BinarySensorDeviceClass.CONNECTIVITY:
            return not has_fault
        return has_fault
