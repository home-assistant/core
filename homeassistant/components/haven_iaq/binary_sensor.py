"""Read-only relay state for HAVEN Controllers."""

from typing import override

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HavenConfigEntry, HavenControllerCoordinator
from .entity import HavenEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HavenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up read-only Controller relay states."""
    coordinator = entry.runtime_data
    if isinstance(coordinator, HavenControllerCoordinator):
        async_add_entities(
            HavenRelayState(coordinator, relay_id) for relay_id in (1, 2)
        )


class HavenRelayState(HavenEntity[HavenControllerCoordinator], BinarySensorEntity):
    """Represent the observed relay output, without control actions."""

    _attr_translation_key = "relay"

    def __init__(self, coordinator: HavenControllerCoordinator, relay_id: int) -> None:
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
        return self.coordinator.data.get(self._relay_id)
