"""Support for Sofar switches."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from modbus_connection import ModbusError
from sofar_modbus import RemoteSwitchOnOff, SofarInverter

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import SofarConfigEntry
from .entity import SofarEntity, SofarEntityDescription, async_remove_unserved_entities

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class SofarSwitchEntityDescription(SwitchEntityDescription, SofarEntityDescription):
    """Describe a Sofar switch entity."""

    value_fn: Callable[[SofarInverter], bool | None]
    write_fn: Callable[[SofarInverter, bool], Awaitable[None]]


SWITCH_DESCRIPTIONS: tuple[SofarSwitchEntityDescription, ...] = (
    SofarSwitchEntityDescription(
        key="remote_switch_on_off",
        component="remote",
        name=None,
        value_fn=lambda device: (
            None
            if (state := device.remote.remote_switch_on_off) is None
            else state is RemoteSwitchOnOff.ON
        ),
        write_fn=lambda device, value: device.remote.async_write_switch(
            RemoteSwitchOnOff.ON if value else RemoteSwitchOnOff.OFF
        ),
    ),
    SofarSwitchEntityDescription(
        key="grid_charging",
        component="self_use",
        translation_key="grid_charging",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.self_use.grid_charging,
        write_fn=lambda device, value: device.self_use.async_write_settings(
            grid_charging=value
        ),
    ),
    SofarSwitchEntityDescription(
        key="battery_priority",
        component="self_use",
        translation_key="battery_priority",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda device: device.self_use.battery_priority,
        write_fn=lambda device, value: device.self_use.async_write_settings(
            battery_priority=value
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SofarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Sofar switch platform."""
    async_remove_unserved_entities(hass, entry, Platform.SWITCH, SWITCH_DESCRIPTIONS)
    runtime_data = entry.runtime_data
    async_add_entities(
        SofarSwitch(runtime_data, description)
        for description in SWITCH_DESCRIPTIONS
        if description.component in runtime_data.served_components
    )


class SofarSwitch(SofarEntity, SwitchEntity):
    """Defines a Sofar switch entity."""

    entity_description: SofarSwitchEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the switch is on."""
        return self.entity_description.value_fn(self.coordinator.device)

    async def _async_write(self, value: bool) -> None:
        """Write the switch state to the device."""
        try:
            await self.entity_description.write_fn(self.coordinator.device, value)
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
            ) from err
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_write(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_write(False)
