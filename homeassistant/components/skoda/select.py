"""Support for Škoda select entities."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from skoda_public_api.api_layer.open_api_client import OpenAPIClient
from skoda_public_api.models.enums import (
    VehicleCapability,
    VehicleDependentParameterName,
    VehicleOperationName,
)

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SkodaConfigEntry, SkodaUpdateCoordinator
from .entity import SkodaEntity, SkodaEntityDescription

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class SkodaSelectEntityDescription(SkodaEntityDescription, SelectEntityDescription):
    """Describes a Škoda select entity."""

    current_option_fn: Callable[[SkodaEntity], str | None]
    select_option_fn: Callable[[OpenAPIClient, str, str], Awaitable[Any]]


def _charging_current_value(entity: SkodaEntity) -> str | None:
    charging = entity.open_api_charging
    if not charging or not charging.settings:
        return None
    if charging.settings.max_charge_current_ac_ampere is None:
        return None
    return str(charging.settings.max_charge_current_ac_ampere)


SELECT_TYPES: tuple[SkodaSelectEntityDescription, ...] = (
    SkodaSelectEntityDescription(
        key="max_charging_current",
        translation_key="max_charging_current",
        entity_category=EntityCategory.CONFIG,
        # The values the API accepts, which are not evenly spaced.
        options=["5", "10", "13", "32"],
        unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        required_capabilities=frozenset({VehicleCapability.CHARGING}),
        required_operations=frozenset({VehicleOperationName.SET_CHARGING_CURRENT}),
        required_parameters=frozenset(
            {VehicleDependentParameterName.MAX_CHARGING_CURRENT_AMPERE}
        ),
        current_option_fn=_charging_current_value,
        select_option_fn=lambda client, vin, option: client.set_charging_current(
            vin, int(option)
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkodaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Škoda select entities from ConfigEntry runtime_data."""
    coordinator = entry.runtime_data.coordinator
    vehicle_response = coordinator.data.vehicle_response

    async_add_entities(
        SkodaSelect(coordinator, description)
        for description in SELECT_TYPES
        if description.is_supported(vehicle_response)
    )


class SkodaSelect(SkodaEntity, SelectEntity):
    """Škoda select entity, driven by its entity description."""

    entity_description: SkodaSelectEntityDescription

    def __init__(
        self,
        coordinator: SkodaUpdateCoordinator,
        description: SkodaSelectEntityDescription,
    ) -> None:
        """Initialize the select entity with a coordinator and its entity description."""
        self.entity_description = description
        super().__init__(coordinator, coordinator.vin)
        self._attr_current_option = description.current_option_fn(self)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the selected option from the latest vehicle data."""
        self._attr_current_option = self.entity_description.current_option_fn(self)
        super()._handle_coordinator_update()

    @override
    async def async_select_option(self, option: str) -> None:
        """Send the selected option to the vehicle."""
        await self.async_send_command(
            self.entity_description.select_option_fn(
                self.coordinator.openapi, self.vin, option
            )
        )
        self._attr_current_option = option
        self.async_write_ha_state()
