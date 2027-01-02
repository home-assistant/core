"""Base entity for the Repetier-Server integration."""

from typing import override

from aiorepetier import PrinterData

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RepetierDataUpdateCoordinator


class RepetierEntity(CoordinatorEntity[RepetierDataUpdateCoordinator]):
    """Base entity for a printer managed by Repetier-Server."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RepetierDataUpdateCoordinator,
        printer_slug: str,
    ) -> None:
        """Initialize the Repetier printer entity."""
        super().__init__(coordinator)
        self._printer_slug = printer_slug
        server_uuid = coordinator.data.server.server_uuid
        printer = coordinator.data.printers[printer_slug]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{server_uuid}_{printer_slug}")},
            name=printer.name,
            sw_version=printer.firmware,
            via_device_id=coordinator.hub_device_id,
        )

    @property
    def printer(self) -> PrinterData:
        """Return the current data for this printer."""
        return self.coordinator.data.printers[self._printer_slug]

    @property
    @override
    def available(self) -> bool:
        """Return True if the server is reachable and the printer exists."""
        return (
            super().available and self._printer_slug in self.coordinator.data.printers
        )
