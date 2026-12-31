"""Base entity for the LG soundbar integration."""

from abc import abstractmethod
from functools import partial
from typing import Any, override

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from . import TemescalBridge
from .const import DOMAIN


class LGSoundbarEntity(Entity):
    """Base entity for an LG soundbar."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, bridge: TemescalBridge, unique_id: str) -> None:
        """Initialize the entity."""
        self._bridge = bridge
        self._attr_unique_id = unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)}, name=bridge.host
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register the callback after hass is ready for it."""
        # Registered first so it also runs when the addition is aborted.
        self.async_on_remove(partial(self._bridge.remove_listener, self.handle_event))
        self._bridge.add_listener(self.handle_event)

    @abstractmethod
    def handle_event(self, response: dict[str, Any]) -> None:
        """Handle responses from the speakers."""

    def update(self) -> None:
        """Ask the device to report its current state."""
        self._bridge.refresh()
