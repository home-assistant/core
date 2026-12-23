"""Support for Duotecno switches."""

from typing import Any, override

from duotecno.unit import BaseUnit, SwitchUnit

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.enum import try_parse_enum

from . import DuotecnoConfigEntry, id_prefix
from .entity import DuotecnoEntity, api_call


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DuotecnoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Velbus switch based on config_entry."""
    async_add_entities(
        DuotecnoSwitch(channel, id_prefix(entry))
        for channel in entry.runtime_data.get_units("SwitchUnit")
    )


class DuotecnoSwitch(DuotecnoEntity, SwitchEntity):
    """Representation of a switch."""

    _unit: SwitchUnit

    def __init__(self, unit: BaseUnit, prefix: str) -> None:
        """Initialize the switch."""
        super().__init__(unit, prefix)
        self._attr_device_class = try_parse_enum(SwitchDeviceClass, unit.device_class)

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        return self._unit.is_on()

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the switch to turn on."""
        await self._unit.turn_on()

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the switch to turn off."""
        await self._unit.turn_off()
