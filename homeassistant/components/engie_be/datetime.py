"""Datetime platform for the ENGIE Belgium integration."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, override

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, DOMAIN, VEHICLE_DEVICE_PREFIX
from .coordinator import (
    EngieBeVehicleData,
    EngieBeVehiclesCoordinator,
    vehicle_ids_from_identifiers,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry

PARALLEL_UPDATES = 1

# ENGIE rejects a departure time further ahead than this
MAX_DEPARTURE_AHEAD = timedelta(days=7)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a departure time entity for each vehicle that supports Smart Charge."""
    coordinator = entry.runtime_data.vehicles
    known_vehicles: set[int] = set()

    @callback
    def _async_add_vehicles() -> None:
        """Add the entities of the Smart Charge vehicles that are not known yet."""
        vehicles: dict[int, EngieBeVehicleData] | None = coordinator.data
        if vehicles is None:
            return
        new_vehicles = {
            vehicle_id
            for vehicle_id, vehicle in vehicles.items()
            if vehicle.smart_charging
        } - known_vehicles
        if not new_vehicles:
            return
        known_vehicles.update(new_vehicles)
        async_add_entities(
            EngieBeDepartureTime(coordinator, vehicle_id) for vehicle_id in new_vehicles
        )

    @callback
    def _async_device_removed(
        event: Event[dr.EventDeviceRegistryUpdatedData],
    ) -> None:
        """Let a later poll add the entity of a removed vehicle device again."""
        if event.data["action"] != "remove":
            return
        device = event.data["device"]
        if device["config_entry_id"] == entry.entry_id:
            known_vehicles.difference_update(
                vehicle_ids_from_identifiers(device["identifiers"])
            )

    entry.async_on_unload(coordinator.async_add_listener(_async_add_vehicles))
    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _async_device_removed)
    )
    _async_add_vehicles()


def departure_time_unique_id(vehicle_id: int) -> str:
    """Return the unique id of a vehicle's Smart Charge departure time entity."""
    return f"{vehicle_id}_smart_charge_departure_time"


class EngieBeDepartureTime(
    CoordinatorEntity[EngieBeVehiclesCoordinator], DateTimeEntity
):
    """Smart Charge departure time of the vehicle's latest charging session."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True
    _attr_translation_key = "smart_charge_departure_time"

    def __init__(
        self,
        coordinator: EngieBeVehiclesCoordinator,
        vehicle_id: int,
    ) -> None:
        """Initialize the departure time entity."""
        super().__init__(coordinator)
        self._vehicle_id = vehicle_id
        vehicle = coordinator.data[vehicle_id].vehicle
        self._attr_unique_id = departure_time_unique_id(vehicle_id)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{VEHICLE_DEVICE_PREFIX}{vehicle_id}")},
            manufacturer=vehicle.brand_name,
            model=vehicle.model_name,
            name=vehicle.display_name or vehicle.model_name,
        )

    @property
    @override
    def available(self) -> bool:
        """Return True while the vehicle has an active Smart Charge session."""
        vehicle = self.coordinator.data.get(self._vehicle_id)
        return super().available and vehicle is not None and vehicle.has_session

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the departure time of the latest charging session."""
        return self.coordinator.data[self._vehicle_id].departure

    @override
    async def async_set_value(self, value: datetime) -> None:
        """Set the departure time of the latest charging session."""
        if value > dt_util.utcnow() + MAX_DEPARTURE_AHEAD:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="smart_charge_departure_too_far",
                translation_placeholders={"days": str(MAX_DEPARTURE_AHEAD.days)},
            )
        await self.coordinator.async_set_departure_time(self._vehicle_id, value)
