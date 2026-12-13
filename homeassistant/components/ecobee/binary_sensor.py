"""Support for Ecobee binary sensors."""

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EcobeeConfigEntry, EcobeeData
from .entity import EcobeeRemoteSensor


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EcobeeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up ecobee binary (occupancy) sensors."""
    data = config_entry.runtime_data
    dev = []
    for index in range(len(data.ecobee.thermostats)):
        for sensor in data.ecobee.get_remote_sensors(index):
            for item in sensor["capability"]:
                if item["type"] != "occupancy":
                    continue

                dev.append(EcobeeBinarySensor(data, sensor, index))

    async_add_entities(dev, True)


class EcobeeBinarySensor(EcobeeRemoteSensor, BinarySensorEntity):
    """Representation of an Ecobee sensor."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, data: EcobeeData, sensor: dict[str, Any], index: int) -> None:
        """Initialize the occupancy sensor."""
        super().__init__(data, index, sensor, "occupancy")

    async def async_update(self) -> None:
        """Get the latest occupancy state."""
        item = await self._async_update_capability()
        self._attr_is_on = item["value"] == "true" if item is not None else None
