"""Support for Sofar numbers."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import override

from modbus_connection import ModbusError
from sofar_modbus import SofarInverter

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import SofarConfigEntry
from .entity import SofarEntity, SofarEntityDescription, async_remove_unserved_entities

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class SofarNumberEntityDescription(NumberEntityDescription, SofarEntityDescription):
    """Describe a Sofar number entity."""

    value_fn: Callable[[SofarInverter], int | None]
    write_fn: Callable[[SofarInverter, int], Awaitable[None]]


NUMBER_DESCRIPTIONS: tuple[SofarNumberEntityDescription, ...] = (
    SofarNumberEntityDescription(
        key="battery_priority_cutoff_soc",
        component="self_use",
        translation_key="battery_priority_cutoff_soc",
        native_unit_of_measurement=PERCENTAGE,
        native_min_value=10,
        native_max_value=100,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.self_use.battery_priority_cutoff_soc,
        write_fn=lambda device, value: device.self_use.async_write_settings(
            battery_priority_cutoff_soc=value
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SofarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Sofar number platform."""
    async_remove_unserved_entities(hass, entry, Platform.NUMBER, NUMBER_DESCRIPTIONS)
    runtime_data = entry.runtime_data
    async_add_entities(
        SofarNumber(runtime_data, description)
        for description in NUMBER_DESCRIPTIONS
        if description.component in runtime_data.served_components
    )


class SofarNumber(SofarEntity, NumberEntity):
    """Defines a Sofar number entity."""

    entity_description: SofarNumberEntityDescription

    @property
    @override
    def native_value(self) -> int | None:
        """Return the setting's current value."""
        return self.entity_description.value_fn(self.coordinator.device)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write the new value to the device."""
        try:
            await self.entity_description.write_fn(self.coordinator.device, int(value))
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
            ) from err
        await self.coordinator.async_request_refresh()
