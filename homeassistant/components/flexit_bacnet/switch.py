"""The Flexit Nordic (BACnet) integration."""

import asyncio.exceptions
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from flexit_bacnet import FlexitBACnet
from flexit_bacnet.bacnet import DecodingError

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import FlexitConfigEntry, FlexitCoordinator
from .entity import FlexitEntity


@dataclass(kw_only=True, frozen=True)
class FlexitSwitchEntityDescription(SwitchEntityDescription):
    """Describes a Flexit switch entity."""

    is_on_fn: Callable[[FlexitBACnet], bool | None]
    turn_on_fn: Callable[[FlexitBACnet], Awaitable[None]]
    turn_off_fn: Callable[[FlexitBACnet], Awaitable[None]]
    exists_fn: Callable[[FlexitBACnet], bool] = lambda _: True


SWITCHES: tuple[FlexitSwitchEntityDescription, ...] = (
    FlexitSwitchEntityDescription(
        key="electric_heater",
        translation_key="electric_heater",
        is_on_fn=lambda data: data.electric_heater,
        turn_on_fn=lambda data: data.enable_electric_heater(),
        turn_off_fn=lambda data: data.disable_electric_heater(),
    ),
    FlexitSwitchEntityDescription(
        key="cooker_hood_mode",
        translation_key="cooker_hood_mode",
        is_on_fn=lambda data: data.cooker_hood_status,
        turn_on_fn=lambda data: data.activate_cooker_hood(),
        turn_off_fn=lambda data: data.deactivate_cooker_hood(),
    ),
    FlexitSwitchEntityDescription(
        key="dehumidification_setpoint_control",
        translation_key="dehumidification_setpoint_control",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda data: data.dehumidification_pid_control,
        turn_on_fn=lambda data: data.enable_dehumidification_pid_control(),
        turn_off_fn=lambda data: data.disable_dehumidification_pid_control(),
        exists_fn=lambda data: data.dehumidification_pid_control is not None,
    ),
    FlexitSwitchEntityDescription(
        key="free_cooling",
        translation_key="free_cooling",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda data: data.free_cooling_enabled,
        turn_on_fn=lambda data: data.enable_free_cooling(),
        turn_off_fn=lambda data: data.disable_free_cooling(),
        exists_fn=lambda data: data.free_cooling_enabled is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FlexitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Flexit (bacnet) switch from a config entry."""
    coordinator = config_entry.runtime_data

    async_add_entities(
        FlexitSwitch(coordinator, description)
        for description in SWITCHES
        if description.exists_fn(coordinator.data)
    )


PARALLEL_UPDATES = 1


class FlexitSwitch(FlexitEntity, SwitchEntity):
    """Representation of a Flexit Switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    entity_description: FlexitSwitchEntityDescription

    def __init__(
        self,
        coordinator: FlexitCoordinator,
        entity_description: FlexitSwitchEntityDescription,
    ) -> None:
        """Initialize Flexit (bacnet) switch."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self._attr_unique_id = (
            f"{coordinator.device.serial_number}-{entity_description.key}"
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return value of the switch."""
        return self.entity_description.is_on_fn(self.coordinator.data)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn switch on."""
        try:
            await self.entity_description.turn_on_fn(self.coordinator.data)
        except (asyncio.exceptions.TimeoutError, ConnectionError, DecodingError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="switch_turn",
                translation_placeholders={
                    "state": "on",
                },
            ) from exc
        finally:
            await self.coordinator.async_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn switch off."""
        try:
            await self.entity_description.turn_off_fn(self.coordinator.data)
        except (asyncio.exceptions.TimeoutError, ConnectionError, DecodingError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="switch_turn",
                translation_placeholders={
                    "state": "off",
                },
            ) from exc
        finally:
            await self.coordinator.async_refresh()
