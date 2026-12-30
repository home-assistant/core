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


@dataclass(frozen=True, kw_only=True)
class EvoProblemSensorDescription(BinarySensorEntityDescription):
    """Describes a binary sensor that follows the other faults of an evohome device."""

    device_class: BinarySensorDeviceClass = BinarySensorDeviceClass.PROBLEM
    # these have a sensor of their own
    excluded_faults: frozenset[FaultType]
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

# The vendor's list of faults isn't documented, so any fault without a sensor of its own
# is a problem, even if its type is unknown. All the other sensors also follow the faults
# of the gateway and the controller.
_ALL_SENSOR_FAULTS: Final = frozenset(
    d.fault_type for d in CONTROLLER_SENSORS + ZONE_SENSORS + DHW_SENSORS
)
GATEWAY_PROBLEM: Final = EvoProblemSensorDescription(
    key="gateway_problem",
    translation_key="gateway_problem",
    excluded_faults=_ALL_SENSOR_FAULTS,
)
CONTROLLER_PROBLEM: Final = EvoProblemSensorDescription(
    key="controller_problem",
    translation_key="controller_problem",
    excluded_faults=_ALL_SENSOR_FAULTS,
    parent_faults=frozenset({FaultType.GWY_X_CL}),
)
ZONE_PROBLEM: Final = EvoProblemSensorDescription(
    key="problem",
    excluded_faults=frozenset(d.fault_type for d in ZONE_SENSORS),
    parent_faults=LOST_PARENT_FAULTS,
)
DHW_PROBLEM: Final = EvoProblemSensorDescription(
    key="problem",
    excluded_faults=frozenset(d.fault_type for d in DHW_SENSORS),
    parent_faults=LOST_PARENT_FAULTS,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EvoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor platform for Evohome."""

    entities: list[EvoBinarySensor | EvoProblemSensor] = []

    for coordinator in entry.runtime_data.locations:
        tcs = coordinator.tcs

        entities.extend(
            EvoBinarySensor(coordinator, tcs, description)
            for description in CONTROLLER_SENSORS
        )
        entities.append(
            EvoProblemSensor(coordinator, tcs, GATEWAY_PROBLEM, source=tcs.gateway)
        )
        entities.append(EvoProblemSensor(coordinator, tcs, CONTROLLER_PROBLEM))
        for zone in tcs.zones:
            if is_valid_zone(zone):
                entities.extend(
                    EvoBinarySensor(coordinator, zone, description)
                    for description in ZONE_SENSORS
                )
                entities.append(EvoProblemSensor(coordinator, zone, ZONE_PROBLEM))
        if tcs.hotwater:
            entities.extend(
                EvoBinarySensor(coordinator, tcs.hotwater, description)
                for description in DHW_SENSORS
            )
            entities.append(EvoProblemSensor(coordinator, tcs.hotwater, DHW_PROBLEM))

    async_add_entities(entities)


def _fault_types(
    *devices: evo.ControlSystem | evo.Gateway | evo.HotWater | evo.Zone,
) -> set[FaultType | str]:
    """Return the types of the active faults of these devices."""
    return {fault[SZ_FAULT_TYPE] for d in devices for fault in d.active_faults}


class EvoFaultSensorBase[
    _DescriptionT: EvoBinarySensorDescription | EvoProblemSensorDescription
](CoordinatorEntity[EvoLocationCoordinator], BinarySensorEntity):
    """Base for a binary sensor that follows the faults of an evohome device."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    entity_description: _DescriptionT

    def __init__(
        self,
        coordinator: EvoLocationCoordinator,
        evo_device: evo.ControlSystem | evo.HotWater | evo.Zone,
        description: _DescriptionT,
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
    def _is_parent_lost(self) -> bool:
        """Return True if a parent is lost, so the state can't be known.

        The vendor's API keeps serving the last known faults of its children.
        """
        tcs = self.coordinator.tcs
        return not self.entity_description.parent_faults.isdisjoint(
            _fault_types(tcs.gateway, tcs)
        )


class EvoBinarySensor(EvoFaultSensorBase[EvoBinarySensorDescription]):
    """Binary sensor that follows a fault of an evohome device."""

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state of the battery/connection, or None if it can't be known."""
        if self._is_parent_lost:
            return None

        tcs = self.coordinator.tcs
        faults = _fault_types(tcs.gateway, tcs, self._evo_device)

        has_fault = self.entity_description.fault_type in faults
        if self.device_class is BinarySensorDeviceClass.CONNECTIVITY:
            return not has_fault
        return has_fault


class EvoProblemSensor(EvoFaultSensorBase[EvoProblemSensorDescription]):
    """Binary sensor that follows any fault that has no sensor of its own."""

    def __init__(
        self,
        coordinator: EvoLocationCoordinator,
        evo_device: evo.ControlSystem | evo.HotWater | evo.Zone,
        description: EvoProblemSensorDescription,
        *,
        source: evo.Gateway | None = None,
    ) -> None:
        """Initialize an Evohome problem sensor.

        The source is what has the faults, if not the device: a gateway has no device.
        """
        super().__init__(coordinator, evo_device, description)
        self._source = source or evo_device

    @property
    @override
    def is_on(self) -> bool | None:
        """Return True if there is such a fault, or None if it can't be known."""
        if self._is_parent_lost:
            return None
        return bool(
            _fault_types(self._source) - self.entity_description.excluded_faults
        )
