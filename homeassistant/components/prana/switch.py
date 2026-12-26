"""Switch platform for Prana integration."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PranaConfigEntry, PranaCoordinator
from .entity import PranaBaseEntity

PARALLEL_UPDATES = 1


class PranaSwitchType(StrEnum):
    """Enumerates Prana switch types exposed by the device API."""

    BOUND = "bound"
    HEATER = "heater"
    NIGHT = "night"
    BOOST = "boost"
    AUTO = "auto"
    AUTO_PLUS = "auto_plus"
    WINTER = "winter"


@dataclass(frozen=True, kw_only=True)
class PranaSwitchEntityDescription(SwitchEntityDescription):
    """Description of a Prana switch entity."""

    key: PranaSwitchType
    value_fn: Callable[[PranaCoordinator], bool]
    supported_fn: Callable[[PranaCoordinator], bool] = lambda _: True


ENTITIES: tuple[PranaSwitchEntityDescription, ...] = (
    PranaSwitchEntityDescription(
        key=PranaSwitchType.BOUND,
        translation_key="bound",
        value_fn=lambda coord: coord.data.bound,
    ),
    PranaSwitchEntityDescription(
        key=PranaSwitchType.HEATER,
        translation_key="heater",
        value_fn=lambda coord: coord.data.heater,
        # Prana Neo has no heater.
        supported_fn=lambda coord: not coord.is_neo,
    ),
    PranaSwitchEntityDescription(
        key=PranaSwitchType.AUTO,
        translation_key="auto",
        value_fn=lambda coord: coord.data.auto,
        supported_fn=lambda coord: not coord.is_neo,
    ),
    # Prana Neo calls the Auto mode "Auto turbo"; same key keeps the unique ID.
    PranaSwitchEntityDescription(
        key=PranaSwitchType.AUTO,
        translation_key="auto_turbo",
        value_fn=lambda coord: coord.data.auto,
        supported_fn=lambda coord: coord.is_neo,
    ),
    PranaSwitchEntityDescription(
        key=PranaSwitchType.AUTO_PLUS,
        translation_key="auto_plus",
        value_fn=lambda coord: coord.data.auto_plus,
        supported_fn=lambda coord: not coord.is_neo,
    ),
    # Prana Neo calls the Auto+ mode "Auto comfort"; same key keeps the unique ID.
    PranaSwitchEntityDescription(
        key=PranaSwitchType.AUTO_PLUS,
        translation_key="auto_comfort",
        value_fn=lambda coord: coord.data.auto_plus,
        supported_fn=lambda coord: coord.is_neo,
    ),
    PranaSwitchEntityDescription(
        key=PranaSwitchType.WINTER,
        translation_key="winter",
        value_fn=lambda coord: coord.data.winter,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Prana switch entities from a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(
        PranaSwitch(coordinator, entity_description)
        for entity_description in ENTITIES
        if entity_description.supported_fn(coordinator)
    )


class PranaSwitch(PranaBaseEntity, SwitchEntity):
    """Representation of a Prana switch (bound/heater/auto/etc)."""

    entity_description: PranaSwitchEntityDescription

    @property
    @override
    def is_on(self) -> bool:
        """Return switch on/off state."""
        return self.entity_description.value_fn(self.coordinator)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self.coordinator.api_client.set_switch(self.entity_description.key, True)
        await self.coordinator.async_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self.coordinator.api_client.set_switch(self.entity_description.key, False)
        await self.coordinator.async_refresh()
