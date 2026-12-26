"""Contains switches exposed by the Starlink integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import StarlinkConfigEntry, StarlinkData, StarlinkUpdateCoordinator
from .entity import StarlinkEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: StarlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up all binary sensors for this entry."""
    descriptions = list(SWITCHES)
    if config_entry.runtime_data.data.sleep is None:
        descriptions.remove(SLEEP_SCHEDULE_SWITCH)
    async_add_entities(
        StarlinkSwitchEntity(config_entry.runtime_data, description)
        for description in descriptions
    )


@dataclass(frozen=True, kw_only=True)
class StarlinkSwitchEntityDescription(SwitchEntityDescription):
    """Describes a Starlink switch entity."""

    value_fn: Callable[[StarlinkData], bool | None]
    turn_on_fn: Callable[[StarlinkUpdateCoordinator], Awaitable[None]]
    turn_off_fn: Callable[[StarlinkUpdateCoordinator], Awaitable[None]]
    available_fn: Callable[[StarlinkData], bool]


class StarlinkSwitchEntity(StarlinkEntity, SwitchEntity):
    """A SwitchEntity for Starlink devices. Handles creating unique IDs."""

    entity_description: StarlinkSwitchEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return True if entity is on."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return super().available and self.entity_description.available_fn(
            self.coordinator.data
        )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        return await self.entity_description.turn_on_fn(self.coordinator)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        return await self.entity_description.turn_off_fn(self.coordinator)


SLEEP_SCHEDULE_SWITCH = StarlinkSwitchEntityDescription(
    key="sleep_schedule",
    translation_key="sleep_schedule",
    device_class=SwitchDeviceClass.SWITCH,
    value_fn=lambda data: data.sleep[2] if data.sleep else None,
    turn_on_fn=lambda coordinator: coordinator.async_set_sleep_schedule_enabled(True),
    turn_off_fn=lambda coordinator: coordinator.async_set_sleep_schedule_enabled(False),
    available_fn=lambda data: data.sleep is not None,
)

SWITCHES = [
    StarlinkSwitchEntityDescription(
        key="stowed",
        translation_key="stowed",
        device_class=SwitchDeviceClass.SWITCH,
        value_fn=lambda data: data.status["state"] == "STOWED",
        turn_on_fn=lambda coordinator: coordinator.async_stow_starlink(True),
        turn_off_fn=lambda coordinator: coordinator.async_stow_starlink(False),
        available_fn=lambda data: True,
    ),
    SLEEP_SCHEDULE_SWITCH,
    StarlinkSwitchEntityDescription(
        key="starlink_positioning_exclusive",
        translation_key="starlink_positioning_exclusive",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda data: (
            None
            if (gps_enabled := data.status.get("gps_enabled")) is None
            else not gps_enabled
        ),
        turn_on_fn=lambda coordinator: coordinator.async_set_gps_enabled(False),
        turn_off_fn=lambda coordinator: coordinator.async_set_gps_enabled(True),
        available_fn=lambda data: True,
    ),
]
