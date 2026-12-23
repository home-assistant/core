"""Support for E3/DC switches."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from e3dc_ess_modbus import Wallbox
from modbus_connection import ModbusError

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, PartKind
from .coordinator import E3dcConfigEntry
from .entity import E3dcPartEntity, async_add_part_entities

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class E3dcWallboxSwitchDescription(SwitchEntityDescription):
    """Describe a wallbox switch."""

    value_fn: Callable[[Wallbox], bool | None]
    write_fn: Callable[[Wallbox, bool], Awaitable[None]]


WALLBOX_SWITCHES: tuple[E3dcWallboxSwitchDescription, ...] = (
    E3dcWallboxSwitchDescription(
        key="charging_allowed",
        translation_key="charging_allowed",
        value_fn=lambda wallbox: wallbox.charging_allowed,
        write_fn=lambda wallbox, value: wallbox.async_write_charging_allowed(value),
    ),
    E3dcWallboxSwitchDescription(
        key="solar_mode",
        translation_key="solar_mode",
        value_fn=lambda wallbox: wallbox.solar_mode,
        write_fn=lambda wallbox, value: wallbox.async_write_solar_mode(value),
    ),
    E3dcWallboxSwitchDescription(
        key="one_phase",
        translation_key="one_phase",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda wallbox: wallbox.one_phase,
        write_fn=lambda wallbox, value: wallbox.async_write_one_phase(value),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: E3dcConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the E3/DC switch platform."""
    async_add_part_entities(
        entry,
        async_add_entities,
        {PartKind.WALLBOX: WALLBOX_SWITCHES},
        E3dcWallboxSwitch,
    )


class E3dcWallboxSwitch(E3dcPartEntity, SwitchEntity):
    """Defines a switch of a wallbox."""

    entity_description: E3dcWallboxSwitchDescription

    @property
    def _wallbox(self) -> Wallbox:
        return self.coordinator.device.wallboxes.slots[self._part.slot]

    @property
    @override
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self._wallbox)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_write(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_write(False)

    async def _async_write(self, value: bool) -> None:
        """Write the switch state, then read back what took effect."""
        try:
            await self.entity_description.write_fn(self._wallbox, value)
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
            ) from err
        await self.coordinator.async_request_refresh()
