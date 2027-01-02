"""Switch platform for La Marzocco espresso machines."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, cast, override

from pylamarzocco import LaMarzoccoMachine
from pylamarzocco.const import MachineMode, ModelName, WidgetType
from pylamarzocco.exceptions import LaMarzoccoError
from pylamarzocco.models import (
    MachineStatus,
    SteamBoilerLevel,
    SteamBoilerTemperature,
    WakeUpScheduleSettings,
)

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import LaMarzoccoConfigEntry, LaMarzoccoUpdateCoordinator
from .entity import (
    LaMarzoccoBaseEntity,
    LaMarzoccoEntity,
    LaMarzoccoEntityDescription,
    async_add_supported_entities,
)

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class LaMarzoccoSwitchEntityDescription(
    LaMarzoccoEntityDescription,
    SwitchEntityDescription,
):
    """Description of a La Marzocco Switch."""

    control_fn: Callable[[LaMarzoccoMachine, bool], Coroutine[Any, Any, bool]]
    is_on_fn: Callable[[LaMarzoccoMachine], bool | None]


ENTITIES: tuple[LaMarzoccoSwitchEntityDescription, ...] = (
    LaMarzoccoSwitchEntityDescription(
        key="steam_boiler_enable",
        translation_key="steam_boiler",
        control_fn=lambda machine, state: machine.set_steam(state),
        is_on_fn=(
            lambda machine: (
                cast(
                    SteamBoilerLevel,
                    machine.dashboard.config[WidgetType.CM_STEAM_BOILER_LEVEL],
                ).enabled
                if WidgetType.CM_STEAM_BOILER_LEVEL in machine.dashboard.config
                else None
            )
        ),
        supported_fn=(
            lambda coordinator: (
                coordinator.device.dashboard.model_name
                in (ModelName.LINEA_MINI_R, ModelName.LINEA_MICRA)
            )
        ),
        bt_offline_mode=True,
    ),
    LaMarzoccoSwitchEntityDescription(
        key="steam_boiler_enable",
        translation_key="steam_boiler",
        control_fn=lambda machine, state: machine.set_steam(state),
        is_on_fn=(
            lambda machine: (
                cast(
                    SteamBoilerTemperature,
                    machine.dashboard.config[WidgetType.CM_STEAM_BOILER_TEMPERATURE],
                ).enabled
            )
        ),
        supported_fn=(
            lambda coordinator: (
                coordinator.device.dashboard.model_name
                not in (ModelName.LINEA_MINI_R, ModelName.LINEA_MICRA)
                and WidgetType.CM_STEAM_BOILER_TEMPERATURE
                in coordinator.device.dashboard.config
            )
        ),
        bt_offline_mode=True,
    ),
    LaMarzoccoSwitchEntityDescription(
        key="smart_standby_enabled",
        translation_key="smart_standby_enabled",
        entity_category=EntityCategory.CONFIG,
        control_fn=lambda machine, state: machine.set_smart_standby(
            enabled=state,
            mode=machine.schedule.smart_wake_up_sleep.smart_stand_by_after,
            minutes=machine.schedule.smart_wake_up_sleep.smart_stand_by_minutes,
        ),
        is_on_fn=lambda machine: (
            machine.schedule.smart_wake_up_sleep.smart_stand_by_enabled
        ),
        bt_offline_mode=True,
    ),
)

MAIN_SWITCH_ENTITY = LaMarzoccoSwitchEntityDescription(
    key="main",
    translation_key="main",
    name=None,
    control_fn=lambda machine, state: machine.set_power(state),
    is_on_fn=(
        lambda machine: (
            cast(
                MachineStatus, machine.dashboard.config[WidgetType.CM_MACHINE_STATUS]
            ).mode
            is MachineMode.BREWING_MODE
            if WidgetType.CM_MACHINE_STATUS in machine.dashboard.config
            else None
        )
    ),
    bt_offline_mode=True,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LaMarzoccoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switch entities and services."""

    coordinator = entry.runtime_data.config_coordinator
    bluetooth_coordinator = entry.runtime_data.bluetooth_coordinator

    async_add_supported_entities(
        coordinator,
        async_add_entities,
        ENTITIES,
        lambda description: LaMarzoccoSwitchEntity(
            coordinator, description, bluetooth_coordinator
        ),
    )

    entities: list[SwitchEntity] = []
    entities.extend(
        LaMarzoccoAutoOnOffSwitchEntity(coordinator, wake_up_sleep_entry)
        for wake_up_sleep_entry in (
            coordinator.device.schedule.smart_wake_up_sleep.schedules
        )
    )

    entities.append(
        LaMarzoccoMainSwitchEntity(
            coordinator, MAIN_SWITCH_ENTITY, bluetooth_coordinator
        )
    )

    async_add_entities(entities)


class LaMarzoccoSwitchEntity(LaMarzoccoEntity, SwitchEntity):
    """Switches representing espresso machine power, prebrew, and auto on/off."""

    entity_description: LaMarzoccoSwitchEntityDescription

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn device on."""
        try:
            await self.entity_description.control_fn(self.coordinator.device, True)
        except (LaMarzoccoError, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="switch_on_error",
                translation_placeholders={"key": self.entity_description.key},
            ) from exc
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn device off."""
        try:
            await self.entity_description.control_fn(self.coordinator.device, False)
        except (LaMarzoccoError, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="switch_off_error",
                translation_placeholders={"key": self.entity_description.key},
            ) from exc
        self.async_write_ha_state()

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if device is on."""
        return self.entity_description.is_on_fn(self.coordinator.device)


class LaMarzoccoMainSwitchEntity(LaMarzoccoSwitchEntity):
    """Switch representing espresso machine main power."""

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return the entity picture."""

        image_url = self.coordinator.device.dashboard.image_url
        return image_url or None  # image URL can be empty string


class LaMarzoccoAutoOnOffSwitchEntity(LaMarzoccoBaseEntity, SwitchEntity):
    """Switch representing espresso machine auto on/off."""

    coordinator: LaMarzoccoUpdateCoordinator
    _attr_translation_key = "auto_on_off"

    def __init__(
        self,
        coordinator: LaMarzoccoUpdateCoordinator,
        schedule_entry: WakeUpScheduleSettings,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, f"auto_on_off_{schedule_entry.identifier}")
        assert schedule_entry.identifier
        self._schedule_entry = schedule_entry
        self._identifier = schedule_entry.identifier
        self._attr_translation_placeholders = {"id": schedule_entry.identifier}
        self._attr_entity_category = EntityCategory.CONFIG

    async def _async_enable(self, state: bool) -> None:
        """Enable or disable the auto on/off schedule."""
        self._schedule_entry.enabled = state
        try:
            await self.coordinator.device.set_wakeup_schedule(self._schedule_entry)
        except (LaMarzoccoError, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="auto_on_off_error",
                translation_placeholders={"id": self._identifier, "state": str(state)},
            ) from exc
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn switch on."""
        await self._async_enable(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn switch off."""
        await self._async_enable(False)

    @property
    @override
    def is_on(self) -> bool:
        """Return true if switch is on."""
        return self._schedule_entry.enabled
