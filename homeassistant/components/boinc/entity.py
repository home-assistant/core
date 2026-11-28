"""Base entity for the BOINC integration."""

from typing import TYPE_CHECKING

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import BoincCoordinator


class BoincEntity(CoordinatorEntity[BoincCoordinator]):
    """Base entity of a BOINC client."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: BoincCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        unique_id = coordinator.config_entry.unique_id
        if TYPE_CHECKING:
            assert unique_id is not None
        self._attr_unique_id = f"{unique_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            name=coordinator.host_info["domain_name"],
        )
