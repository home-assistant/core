"""Base entity for the KEBA charging station integration."""

from typing import override

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from . import KebaHandler


class KebaEntity(Entity):
    """Base class for the entities of a KEBA charging station."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, keba: KebaHandler, entity_type: str) -> None:
        """Initialize the entity."""
        self._keba = keba
        self._attr_unique_id = f"{keba.device_id}_{entity_type}"
        self._attr_device_info = keba.device_info

    @callback
    def update_callback(self) -> None:
        """Schedule a state update."""
        self.async_schedule_update_ha_state(True)

    @override
    async def async_added_to_hass(self) -> None:
        """Add update callback after being added to hass."""
        self.async_on_remove(self._keba.add_update_listener(self.update_callback))
