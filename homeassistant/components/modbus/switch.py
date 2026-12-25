"""Support for Modbus switches."""

from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import CONF_NAME, CONF_SWITCHES, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import ModbusConfigEntry, async_get_platform_configs, get_hub
from .entity import ModbusToggleEntity

PARALLEL_UPDATES = 1


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Read configuration and create Modbus switches."""
    if discovery_info is None or not (switches := discovery_info[CONF_SWITCHES]):
        return
    hub = get_hub(hass, discovery_info[CONF_NAME])
    async_add_entities(ModbusSwitch(hass, hub, config) for config in switches)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Modbus switches from a config entry."""
    for subentry_id, config in async_get_platform_configs(
        entry, Platform.SWITCH, CONF_SWITCHES
    ):
        async_add_entities(
            [ModbusSwitch(hass, entry.runtime_data, config)],
            config_subentry_id=subentry_id,
        )


class ModbusSwitch(ModbusToggleEntity, SwitchEntity):
    """Base class representing a Modbus switch."""

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Set switch on."""
        await self.async_turn(self.command_on)
