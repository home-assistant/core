"""Button platform for La Marzocco espresso machines."""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, override

from pylamarzocco.exceptions import LaMarzoccoError

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothScanningMode,
    async_address_present,
    async_register_callback,
    async_track_unavailable,
)
from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import (
    LaMarzoccoBluetoothUpdateCoordinator,
    LaMarzoccoConfigEntry,
    LaMarzoccoUpdateCoordinator,
)
from .entity import LaMarzoccoEntity, LaMarzoccoEntityDescription

PARALLEL_UPDATES = 1
BACKFLUSH_ENABLED_DURATION = 15


@dataclass(frozen=True, kw_only=True)
class LaMarzoccoButtonEntityDescription[
    _CoordinatorT: LaMarzoccoUpdateCoordinator = LaMarzoccoUpdateCoordinator
](
    LaMarzoccoEntityDescription,
    ButtonEntityDescription,
):
    """Description of a La Marzocco button."""

    press_fn: Callable[[_CoordinatorT], Coroutine[Any, Any, None]]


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

BLUETOOTH_ENTITIES: tuple[
    LaMarzoccoButtonEntityDescription[LaMarzoccoBluetoothUpdateCoordinator], ...
] = (
    LaMarzoccoButtonEntityDescription(
        key="connect_bluetooth",
        translation_key="connect_bluetooth",
        press_fn=lambda coordinator: coordinator.async_keep_shot_timer_connected(),
    ),
    LaMarzoccoButtonEntityDescription(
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


class LaMarzoccoButtonEntity[
    _CoordinatorT: LaMarzoccoUpdateCoordinator = LaMarzoccoUpdateCoordinator
](LaMarzoccoEntity, ButtonEntity):
    """La Marzocco Button Entity."""

    coordinator: _CoordinatorT
    entity_description: LaMarzoccoButtonEntityDescription[_CoordinatorT]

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


class LaMarzoccoBluetoothButtonEntity(
    LaMarzoccoButtonEntity[LaMarzoccoBluetoothUpdateCoordinator]
):
    """Button connecting or disconnecting the Bluetooth shot timer."""

    @property
    @override
    def available(self) -> bool:
        """Return True if the machine supports the shot timer and is in range."""
        return (
            super().available
            and self.coordinator.shot_timer_supported
            # the machine may stop advertising while it is connected
            and (
                self.coordinator.device.bluetooth_connected
                or async_address_present(
                    self.hass,
                    self.coordinator.config_entry.data[CONF_MAC],
                    connectable=True,
                )
            )
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Update the availability when the machine gets in or out of range."""
        await super().async_added_to_hass()
        address = self.coordinator.config_entry.data[CONF_MAC]
        self.async_on_remove(
            async_track_unavailable(
                self.hass, self._async_reachability_changed, address, connectable=True
            )
        )
        self.async_on_remove(
            async_register_callback(
                self.hass,
                self._async_reachability_changed,
                BluetoothCallbackMatcher(address=address, connectable=True),
                BluetoothScanningMode.PASSIVE,
            )
        )

    @callback
    def _async_reachability_changed(self, *_: Any) -> None:
        """Write the state when the machine is seen or no longer seen."""
        self.async_write_ha_state()
