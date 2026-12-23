"""Support for Škoda switches."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from skoda_public_api.api_layer.open_api_client import OpenAPIClient
from skoda_public_api.models.enums import (
    ChargingState,
    MaxChargeCurrentAcState,
    VehicleCapability,
    VehicleDependentParameterName,
    VehicleOperationName,
    VentilationState,
)

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SkodaConfigEntry, SkodaUpdateCoordinator
from .entity import SkodaEntity, SkodaEntityDescription

PARALLEL_UPDATES = 1

_VENTILATION_STATE_MAP = {
    VentilationState.OFF: False,
    VentilationState.PREHEATING: True,
    VentilationState.VENTILATION: True,
}


@dataclass(frozen=True, kw_only=True)
class SkodaSwitchEntityDescription(SkodaEntityDescription, SwitchEntityDescription):
    """Describes a Škoda switch entity."""

    is_on_fn: Callable[[SkodaEntity], bool | None]
    turn_on_fn: Callable[[OpenAPIClient, str], Awaitable[Any]]
    turn_off_fn: Callable[[OpenAPIClient, str], Awaitable[Any]]


def _charging_value(entity: SkodaEntity) -> bool | None:
    charging = entity.open_api_charging
    if not charging or not charging.status:
        return None
    if charging.status.state in (None, ChargingState.UNKNOWN):
        return None
    return charging.status.state == ChargingState.CHARGING


def _reduced_charging_current_value(entity: SkodaEntity) -> bool | None:
    charging = entity.open_api_charging
    if not charging or not charging.settings:
        return None
    if charging.settings.max_charge_current_ac in (
        None,
        MaxChargeCurrentAcState.UNKNOWN,
    ):
        return None
    return charging.settings.max_charge_current_ac == MaxChargeCurrentAcState.REDUCED


def _active_ventilation_value(entity: SkodaEntity) -> bool | None:
    active_ventilation = entity.open_api_active_ventilation
    if active_ventilation is None:
        return None
    return _VENTILATION_STATE_MAP.get(active_ventilation.state)


SWITCH_TYPES: tuple[SkodaSwitchEntityDescription, ...] = (
    SkodaSwitchEntityDescription(
        key="charging",
        translation_key="charging",
        required_capabilities=frozenset({VehicleCapability.CHARGING}),
        required_operations=frozenset(
            {VehicleOperationName.START_CHARGING, VehicleOperationName.STOP_CHARGING}
        ),
        is_on_fn=_charging_value,
        turn_on_fn=lambda client, vin: client.start_charging(vin),
        turn_off_fn=lambda client, vin: client.stop_charging(vin),
    ),
    SkodaSwitchEntityDescription(
        key="active_ventilation",
        translation_key="active_ventilation",
        required_capabilities=frozenset({VehicleCapability.ACTIVE_VENTILATION}),
        required_operations=frozenset(
            {
                VehicleOperationName.START_ACTIVE_VENTILATION,
                VehicleOperationName.STOP_ACTIVE_VENTILATION,
            }
        ),
        is_on_fn=_active_ventilation_value,
        turn_on_fn=lambda client, vin: client.start_active_ventilation(vin),
        turn_off_fn=lambda client, vin: client.stop_active_ventilation(vin),
    ),
    SkodaSwitchEntityDescription(
        key="reduced_charging_current",
        translation_key="reduced_charging_current",
        entity_category=EntityCategory.CONFIG,
        required_capabilities=frozenset({VehicleCapability.CHARGING}),
        required_operations=frozenset({VehicleOperationName.SET_CHARGING_CURRENT}),
        required_parameters=frozenset({VehicleDependentParameterName.CHARGING_CURRENT}),
        is_on_fn=_reduced_charging_current_value,
        turn_on_fn=lambda client, vin: client.set_charging_current_reduced(vin, True),
        turn_off_fn=lambda client, vin: client.set_charging_current_reduced(vin, False),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkodaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Škoda switches from ConfigEntry runtime_data."""
    coordinator = entry.runtime_data.coordinator
    vehicle_response = coordinator.data.vehicle_response

    async_add_entities(
        SkodaSwitch(coordinator, description)
        for description in SWITCH_TYPES
        if description.is_supported(vehicle_response)
    )


class SkodaSwitch(SkodaEntity, SwitchEntity):
    """Škoda switch entity, driven by its entity description."""

    entity_description: SkodaSwitchEntityDescription

    def __init__(
        self,
        coordinator: SkodaUpdateCoordinator,
        description: SkodaSwitchEntityDescription,
    ) -> None:
        """Initialize the switch with a coordinator and its entity description."""
        self.entity_description = description
        super().__init__(coordinator, coordinator.vin)
        self._attr_is_on = description.is_on_fn(self)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the switch state from the latest vehicle data."""
        self._attr_is_on = self.entity_description.is_on_fn(self)
        super()._handle_coordinator_update()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self.async_send_command(
            self.entity_description.turn_on_fn(self.coordinator.openapi, self.vin)
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self.async_send_command(
            self.entity_description.turn_off_fn(self.coordinator.openapi, self.vin)
        )
        self._attr_is_on = False
        self.async_write_ha_state()
