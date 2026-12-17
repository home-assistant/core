"""Button platform for La Marzocco espresso machines."""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, override

from pylamarzocco.exceptions import LaMarzoccoError

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import (
    LaMarzoccoBluetoothUpdateCoordinator,
    LaMarzoccoConfigEntry,
    LaMarzoccoUpdateCoordinator,
)
from .entity import LaMarzoccoBaseEntity, LaMarzoccoEntity, LaMarzoccoEntityDescription

PARALLEL_UPDATES = 1
BACKFLUSH_ENABLED_DURATION = 15


@dataclass(frozen=True, kw_only=True)
class LaMarzoccoButtonEntityDescription(
    LaMarzoccoEntityDescription,
    ButtonEntityDescription,
):
    """Description of a La Marzocco button."""

    press_fn: Callable[[LaMarzoccoUpdateCoordinator], Coroutine[Any, Any, None]]


@dataclass(frozen=True, kw_only=True)
class LaMarzoccoBluetoothButtonEntityDescription(ButtonEntityDescription):
    """Description of a La Marzocco Bluetooth connection button."""

    press_fn: Callable[[LaMarzoccoBluetoothUpdateCoordinator], None]


async def async_backflush_and_update(coordinator: LaMarzoccoUpdateCoordinator) -> None:
    """Press backflush button."""
    await coordinator.device.start_backflush()
    # lib will set state optimistically
    coordinator.async_set_updated_data(None)
    # backflush is enabled for 15 seconds
    # then turns off automatically
    await asyncio.sleep(BACKFLUSH_ENABLED_DURATION + 1)
    await coordinator.async_request_refresh()


ENTITIES: tuple[LaMarzoccoButtonEntityDescription, ...] = (
    LaMarzoccoButtonEntityDescription(
        key="start_backflush",
        translation_key="start_backflush",
        press_fn=async_backflush_and_update,
    ),
)

BLUETOOTH_ENTITIES: tuple[LaMarzoccoBluetoothButtonEntityDescription, ...] = (
    LaMarzoccoBluetoothButtonEntityDescription(
        key="connect_bluetooth",
        translation_key="connect_bluetooth",
        press_fn=lambda coordinator: coordinator.async_keep_shot_timer_connected(),
    ),
    LaMarzoccoBluetoothButtonEntityDescription(
        key="disconnect_bluetooth",
        translation_key="disconnect_bluetooth",
        press_fn=lambda coordinator: coordinator.async_release_shot_timer(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LaMarzoccoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up button entities."""

    coordinator = entry.runtime_data.config_coordinator
    entities: list[ButtonEntity] = [
        LaMarzoccoButtonEntity(coordinator, description)
        for description in ENTITIES
        if description.supported_fn(coordinator)
    ]
    if (bluetooth_coordinator := entry.runtime_data.bluetooth_coordinator) is not None:
        entities.extend(
            LaMarzoccoBluetoothButtonEntity(bluetooth_coordinator, description)
            for description in BLUETOOTH_ENTITIES
        )
    async_add_entities(entities)


class LaMarzoccoButtonEntity(LaMarzoccoEntity, ButtonEntity):
    """La Marzocco Button Entity."""

    entity_description: LaMarzoccoButtonEntityDescription

    @override
    async def async_press(self) -> None:
        """Press button."""
        try:
            await self.entity_description.press_fn(self.coordinator)
        except (LaMarzoccoError, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="button_error",
                translation_placeholders={
                    "key": self.entity_description.key,
                },
            ) from exc


class LaMarzoccoBluetoothButtonEntity(LaMarzoccoBaseEntity, ButtonEntity):
    """Button connecting or disconnecting the Bluetooth shot timer."""

    coordinator: LaMarzoccoBluetoothUpdateCoordinator
    entity_description: LaMarzoccoBluetoothButtonEntityDescription

    def __init__(
        self,
        coordinator: LaMarzoccoBluetoothUpdateCoordinator,
        entity_description: LaMarzoccoBluetoothButtonEntityDescription,
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator, entity_description.key)
        self.entity_description = entity_description

    @property
    @override
    def available(self) -> bool:
        """Return True if the machine supports the Bluetooth shot timer."""
        return self.coordinator.shot_timer_supported

    @override
    async def async_press(self) -> None:
        """Press button."""
        self.entity_description.press_fn(self.coordinator)
