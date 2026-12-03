"""Base entity definition for Nintendo parental controls."""

from typing import override

from pynintendoparental.device import Device

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NintendoUpdateCoordinator


class NintendoDevice(CoordinatorEntity[NintendoUpdateCoordinator]):
    """Represent a Nintendo Switch."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: NintendoUpdateCoordinator, device: Device, key: str
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.device_id}_{key}"
        # Until a console's first update succeeds, the library still holds
        # its entry from the device list, which nests these under "device".
        extra = device.extra.get("device", device.extra)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.device_id)},
            manufacturer="Nintendo",
            name=device.name,
            sw_version=extra.get("firmwareVersion", {}).get("displayedVersion"),
            model=device.model,
            model_id=device.generation,
            serial_number=extra.get("serialNumber"),
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the entity is available."""
        return super().available and self.coordinator.device_available(
            self._device.device_id
        )

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is loaded."""
        await super().async_added_to_hass()
        self._device.add_device_callback(self.async_write_ha_state)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """When will be removed from HASS."""
        self._device.remove_device_callback(self.async_write_ha_state)
        await super().async_will_remove_from_hass()
