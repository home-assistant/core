"""Base entity for the Google Wifi integration."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import GoogleWifiCoordinator


class GoogleWifiEntity(CoordinatorEntity[GoogleWifiCoordinator]):
    """Representation of a Google Wifi entity."""

    def __init__(
        self,
        coordinator: GoogleWifiCoordinator,
        description: EntityDescription,
    ) -> None:
        """Initialize a Google Wifi entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_name = f"{coordinator.config_entry.title} {description.name}"
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.config_entry.entry_id)},
        )
