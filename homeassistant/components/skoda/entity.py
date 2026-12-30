"""Entity base for the Škoda integration."""

from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any

from skoda_public_api.api_layer.exceptions import OpenApiError, OpenApiTimeoutError
from skoda_public_api.models.active_ventilation import ActiveVentilation
from skoda_public_api.models.air_conditioning import AirConditioning
from skoda_public_api.models.auxiliary_heating import AuxiliaryHeating
from skoda_public_api.models.charging import Charging
from skoda_public_api.models.driving_range import FuelStatus
from skoda_public_api.models.enums import (
    VehicleCapability,
    VehicleDependentParameterName,
    VehicleOperationName,
)
from skoda_public_api.models.vehicle import Odometer, VehicleObject, VehicleResponse

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SkodaUpdateCoordinator

_COMMAND_ERRORS: dict[int | None, str] = {
    422: "command_not_supported",
    429: "rate_limit_exceeded",
    504: "vehicle_not_responding",
}


@dataclass(frozen=True, kw_only=True)
class SkodaEntityDescription(EntityDescription):
    """Describes a Škoda entity that controls the vehicle."""

    required_capabilities: frozenset[VehicleCapability]
    required_operations: frozenset[VehicleOperationName]
    required_parameters: frozenset[VehicleDependentParameterName] = frozenset()

    def is_supported(self, vehicle_response: VehicleResponse) -> bool:
        """Return whether the vehicle supports this entity.

        The operations list can be temporarily unavailable, in which case only
        the capabilities are checked so a transient error does not hide the entity.
        Required parameters must be listed, as the API rejects the other ones.
        """
        if not self.required_capabilities <= vehicle_response.supported_capabilities():
            return False
        if self.required_parameters:
            return all(
                self.required_parameters
                <= (vehicle_response.supported_parameters(operation) or set())
                for operation in self.required_operations
            )
        operations = vehicle_response.supported_operations()
        return operations is None or self.required_operations <= operations


class SkodaEntity(CoordinatorEntity[SkodaUpdateCoordinator]):
    """Class for all the entities in the integration."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SkodaUpdateCoordinator, vin: str) -> None:
        """Initialize the entity with a unique ID based on VIN and entity key."""
        super().__init__(coordinator)
        self.vin = vin
        self._attr_unique_id = f"{vin}_{self.entity_description.key}"

        vehicle_name = coordinator.data.vehicle_response.vehicle.name or (
            f"Škoda {vin}"
        )

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, vin)},
            name=vehicle_name,
            manufacturer="Škoda Auto",
            model=vehicle_name,
            serial_number=vin,
        )

    @property
    def open_api_vehicle(self) -> VehicleObject:
        """Returns main VehicleObject from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle

    @property
    def open_api_odometer(self) -> Odometer | None:
        """Returns main Odometer from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle.odometer

    @property
    def open_api_air_conditioning(self) -> AirConditioning | None:
        """Returns main AirConditioning from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle.air_conditioning

    @property
    def open_api_driving_range(self) -> FuelStatus | None:
        """Returns main FuelStatus from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle.fuel_status

    @property
    def open_api_charging(self) -> Charging | None:
        """Returns main Charging from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle.charging

    @property
    def open_api_active_ventilation(self) -> ActiveVentilation | None:
        """Returns main ActiveVentilation from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle.active_ventilation

    @property
    def open_api_auxiliary_heating(self) -> AuxiliaryHeating | None:
        """Returns main AuxiliaryHeating from new OpenAPI."""
        return self.coordinator.data.vehicle_response.vehicle.auxiliary_heating

    async def async_send_command(
        self, command: Awaitable[Any], *, failure_key: str = "command_failed"
    ) -> None:
        """Send a command to the vehicle, raising a translated error on failure.

        The failure key is the translation used when the API gives no more
        specific reason.
        """
        try:
            await command
        except OpenApiTimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="vehicle_not_responding",
            ) from err
        except OpenApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=_COMMAND_ERRORS.get(err.status_code, failure_key),
            ) from err
