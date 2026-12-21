"""Base entity for the WeatherFlow integration."""

from typing import override

from pyweatherflowudp.device import WeatherFlowDevice

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity, EntityDescription

from .const import DOMAIN
from .coordinator import WeatherFlowCoordinator


class WeatherFlowEntity(Entity):
    """Base entity for WeatherFlow devices."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: WeatherFlowCoordinator,
        device: WeatherFlowDevice,
        description: EntityDescription,
    ) -> None:
        """Initialize a WeatherFlow entity."""
        self.coordinator = coordinator
        self.device = device
        self.entity_description = description
        self._attr_unique_id = f"{device.serial_number}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.serial_number)},
            manufacturer="WeatherFlow",
            model=device.model,
            name=device.serial_number,
            serial_number=device.serial_number,
            sw_version=device.firmware_revision,
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return super().available and self.coordinator.is_device_available(
            self.device.serial_number
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to device availability updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self.coordinator.signal_device_availability(self.device.serial_number),
                self.async_write_ha_state,
            )
        )
