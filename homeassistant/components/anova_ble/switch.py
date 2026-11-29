"""Timer switch for the Anova BLE integration."""

from typing import Any, override

from homeassistant.components.switch import SwitchEntity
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
    """Set up the Anova timer switch."""
    async_add_entities([AnovaTimerSwitch(entry.runtime_data)])


class AnovaTimerSwitch(AnovaBLEEntity, SwitchEntity):
    """Runs the cooker's timer; it only counts down while cooking."""

    _attr_translation_key = "timer"

    def __init__(self, coordinator: AnovaBLECoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, "timer")

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the timer is counting down."""
        return self.coordinator.data.timer_running

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Resume a paused timer, or start one for the set duration."""
        state = self.coordinator.data
        paused = state.timer_minutes > 0 and not state.timer_running
        await self._async_command(
            self.coordinator.client.async_start_timer(
                None if paused else self.coordinator.timer_minutes
            )
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Pause the timer; cooking continues."""
        await self._async_command(self.coordinator.client.async_stop_timer())
