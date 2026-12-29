"""Support for Binary Sensor entities of the Evohome integration."""

from typing import override

import evohomeasync2 as evo
from evohomeasync2.const import SZ_FAULT_TYPE

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import EvoConfigEntry, EvoLocationCoordinator
from .entity import evo_device_info, is_valid_zone
from .helpers import unique_zone_id

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EvoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor platform for Evohome."""

    entities: list[EvoBatterySensor] = []

    # the vendor's API has no known low battery fault for a controller
    for coordinator in entry.runtime_data.locations:
        tcs = coordinator.tcs

        entities.extend(
            EvoBatterySensor(coordinator, z, unique_zone_id(z))
            for z in tcs.zones
            if is_valid_zone(z)
        )
        if tcs.hotwater:
            entities.append(
                EvoBatterySensor(coordinator, tcs.hotwater, tcs.hotwater.id)
            )

    async_add_entities(entities)


class EvoBatterySensor(CoordinatorEntity[EvoLocationCoordinator], BinarySensorEntity):
    """Low battery sensor for the devices (e.g. actuator, sensor) of a zone or DHW."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EvoLocationCoordinator,
        evo_device: evo.HotWater | evo.Zone,
        unique_id: str,
    ) -> None:
        """Initialize an Evohome battery sensor."""
        super().__init__(coordinator, context=evo_device.id)

        self._evo_device = evo_device

        self._attr_device_info = evo_device_info(coordinator, evo_device)
        self._attr_unique_id = f"{unique_id}_battery"

    @property
    @override
    def is_on(self) -> bool:
        """Return True if there is an active low battery fault."""
        # the library's enum of fault types is incomplete, so match by suffix
        return any(
            fault[SZ_FAULT_TYPE].endswith("_low_battery")
            for fault in self._evo_device.active_faults
        )
