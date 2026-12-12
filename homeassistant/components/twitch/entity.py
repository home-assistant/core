"""Base entity for the Twitch integration."""

from typing import override

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TwitchCoordinator, TwitchUpdate


class TwitchEntity(CoordinatorEntity[TwitchCoordinator]):
    """Base entity for a Twitch channel, with one device per channel."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TwitchCoordinator, channel_id: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.channel_id = channel_id
        self._is_owner = channel_id == coordinator.current_user.id
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, channel_id)},
            manufacturer="Twitch",
            name=self.channel.name,
        )

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and (
            self._is_owner or self.channel_id in self.coordinator.data.channels
        )

    @property
    def channel(self) -> TwitchUpdate:
        """Return the channel data."""
        if self._is_owner:
            return self.coordinator.data.owner
        return self.coordinator.data.channels[self.channel_id]
