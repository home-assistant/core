"""Base entity for the WeatherFlow integration."""

from pyweatherflowudp.device import WeatherFlowDevice

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription

from .const import DOMAIN


class WeatherFlowEntity(Entity):
    """Base entity for WeatherFlow devices."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        device: WeatherFlowDevice,
        description: EntityDescription,
    ) -> None:
        """Initialize a WeatherFlow entity."""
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
