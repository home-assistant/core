"""Clear alarm button for the Anova BLE integration."""

from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AnovaBLEConfigEntry, AnovaBLECoordinator
from .entity import AnovaBLEEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnovaBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Anova clear alarm button."""
    async_add_entities([AnovaClearAlarmButton(entry.runtime_data)])


class AnovaClearAlarmButton(AnovaBLEEntity, ButtonEntity):
    """Clears an alarm such as low water."""

    _attr_translation_key = "clear_alarm"

    def __init__(self, coordinator: AnovaBLECoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, "clear_alarm")

    @override
    async def async_press(self) -> None:
        """Clear the alarm."""
        await self._async_command(self.coordinator.client.async_clear_alarm())
