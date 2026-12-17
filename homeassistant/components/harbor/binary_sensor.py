"""Binary sensor entities for Harbor."""

from typing import override

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HarborConfigEntry, HarborCoordinator
from .entity import HarborEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Harbor binary sensors from a config entry."""
    async_add_entities([HarborNightVisionBinarySensor(entry.runtime_data)])


class HarborNightVisionBinarySensor(HarborEntity, BinarySensorEntity):
    """Whether the camera's infrared night vision is on right now.

    Unlike the night mode select, this follows the camera, which switches
    night vision on and off by itself when the select is set to auto.
    """

    _attr_translation_key = "night_vision"

    def __init__(self, coordinator: HarborCoordinator) -> None:
        """Initialize the night vision binary sensor."""
        super().__init__(coordinator, "night_vision")

    @override
    @property
    def is_on(self) -> bool | None:
        """Return true if night vision is on."""
        return self.coordinator.data.values.get("night_mode")
