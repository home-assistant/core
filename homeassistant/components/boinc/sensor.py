"""Sensors for the BOINC integration."""

from typing import override

from aioboinc import ActiveTaskState

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BoincConfigEntry, BoincCoordinator
from .entity import BoincEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BoincConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the BOINC sensors."""
    async_add_entities([BoincRunningTasksSensor(entry.runtime_data)])


class BoincRunningTasksSensor(BoincEntity, SensorEntity):
    """Number of tasks a BOINC client is computing."""

    _attr_translation_key = "running_tasks"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: BoincCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "running_tasks")

    @property
    @override
    def native_value(self) -> int:
        """Return the number of tasks being computed."""
        return sum(
            "active_task" in result
            and result["active_task"]["active_task_state"] == ActiveTaskState.EXECUTING
            for result in self.coordinator.data.results
        )
