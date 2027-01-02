"""The AirVisual Pro integration."""

from typing import override

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AirVisualProCoordinator


class AirVisualProEntity(CoordinatorEntity[AirVisualProCoordinator]):
    """Define a generic AirVisual Pro entity."""

    def __init__(
        self, coordinator: AirVisualProCoordinator, description: EntityDescription
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)

        self._attr_unique_id = f"{coordinator.data['serial_number']}_{description.key}"
        self.entity_description = description

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device registry information for this entity."""
        # Some original AirVisual Nodes do not report a MAC address
        mac = self.coordinator.data["status"].get("mac_address")
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.data["serial_number"])},
            connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
            manufacturer="AirVisual",
            model=str(self.coordinator.data["status"]["model"]),
            name=self.coordinator.data["settings"]["node_name"],
            hw_version=self.coordinator.data["status"]["system_version"],
            sw_version=self.coordinator.data["status"]["app_version"],
        )
