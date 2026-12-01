"""Read-only relay state for HAVEN Controllers."""

from typing import cast, override

from haveniaq import ControllerData, ProductType

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HavenConfigEntry, HavenDataUpdateCoordinator
from .entity import HavenEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HavenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up read-only Controller relay states."""
    coordinator = entry.runtime_data
    if coordinator.info.product_type == ProductType.CENTRAL_AIR_CONTROLLER:
        async_add_entities(
            HavenRelayState(coordinator, relay_id) for relay_id in (1, 2)
        )


class HavenRelayState(HavenEntity, BinarySensorEntity):
    """Represent the observed relay output, without control actions."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_translation_key = "relay"

    def __init__(self, coordinator: HavenDataUpdateCoordinator, relay_id: int) -> None:
        """Initialize the relay state."""
        super().__init__(coordinator)
        self._relay_id = relay_id
        self._attr_unique_id = (
            f"{coordinator.info.serial_number}_relay_{relay_id}_state"
        )
        self._attr_translation_placeholders = {"relay_id": str(relay_id)}

    @property
    @override
    def is_on(self) -> bool | None:
        """Return None if the relay was absent from the response."""
        data = cast(ControllerData, self.coordinator.data)
        return next(
            (relay.state for relay in data.relays if relay.relay_id == self._relay_id),
            None,
        )
