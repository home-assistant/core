"""Base entity for VARTA."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import VartaCoordinator


class VartaEntity(CoordinatorEntity[VartaCoordinator]):
    """Common base for VARTA entities."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: VartaCoordinator, description: EntityDescription
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        serial = coordinator.data.serial
        self._attr_unique_id = f"{serial}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            serial_number=serial,
            sw_version=coordinator.data.ems_version,
        )
