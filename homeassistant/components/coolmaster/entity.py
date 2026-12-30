"""Base entity for Coolmaster integration."""

from typing import override

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import CoolmasterDataUpdateCoordinator


class CoolmasterEntity(CoordinatorEntity[CoolmasterDataUpdateCoordinator]):
    """Representation of a Coolmaster entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CoolmasterDataUpdateCoordinator,
        unit_id: str,
    ) -> None:
        """Initiate CoolmasterEntity."""
        super().__init__(coordinator)
        self._unit_id: str = unit_id
        self._unit = coordinator.data[self._unit_id]
        entry_id = coordinator.config_entry.entry_id
        self._attr_device_info: DeviceInfo = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}-{unit_id}")},
            manufacturer="CoolAutomation",
            model="CoolMasterNet",
            name=unit_id,
            serial_number=unit_id,
            sw_version=coordinator.info["version"],
        )
        if hasattr(self, "entity_description"):
            self._attr_unique_id: str = (
                f"{entry_id}-{unit_id}-{self.entity_description.key}"
            )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        self._unit = self.coordinator.data[self._unit_id]
        super()._handle_coordinator_update()
