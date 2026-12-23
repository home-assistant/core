"""Support for Duotecno binary sensors."""

from typing import override

from duotecno.unit import BaseUnit, ControlUnit, VirtualUnit

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.enum import try_parse_enum

from . import DuotecnoConfigEntry, id_prefix
from .entity import DuotecnoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DuotecnoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Duotecno binary sensor on config_entry."""
    async_add_entities(
        DuotecnoBinarySensor(channel, id_prefix(entry))
        for channel in entry.runtime_data.get_units(["ControlUnit", "VirtualUnit"])
    )


class DuotecnoBinarySensor(DuotecnoEntity, BinarySensorEntity):
    """Representation of a DuotecnoBinarySensor."""

    _unit: ControlUnit | VirtualUnit

    def __init__(self, unit: BaseUnit, prefix: str) -> None:
        """Initialize the binary sensor."""
        super().__init__(unit, prefix)
        self._attr_device_class = try_parse_enum(
            BinarySensorDeviceClass, unit.device_class
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the binary sensor is on."""
        return self._unit.is_on()
