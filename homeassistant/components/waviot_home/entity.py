"""Base entity for the WAVIoT HOME integration."""

from typing import override

from aiowaviot_home import WaviotDevice

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import WaviotCoordinator


class WaviotEntity(CoordinatorEntity[WaviotCoordinator]):
    """Base class of all WAVIoT HOME entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: WaviotCoordinator, device: WaviotDevice) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.device = device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.modem_id)},
            manufacturer="WAVIoT",
            model=device.model,
            serial_number=device.modem_id,
            translation_key=device.kind,
            translation_placeholders={"modem_id": device.modem_id},
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if the device reported a status in the last poll."""
        return super().available and self.device.modem_id in self.coordinator.data
