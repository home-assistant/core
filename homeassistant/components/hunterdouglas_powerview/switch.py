"""Switches for Hunter Douglas PowerView schedules."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, override

from aiopvapi.helpers.constants import FUNCTION_SCHEDULE
from aiopvapi.resources.automation import Automation

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PowerviewScheduleUpdateCoordinator
from .entity import HDEntity
from .model import PowerviewConfigEntry, PowerviewDeviceInfo


@dataclass(frozen=True, kw_only=True)
class PowerviewSwitchDescription(SwitchEntityDescription):
    """Describe a PowerView switch entity."""

    entity_category: EntityCategory = EntityCategory.CONFIG
    fn_create_entity: Callable[[Automation], bool]
    fn_isenabled: Callable[[Automation], bool]


SWITCHES: Final = (
    PowerviewSwitchDescription(
        key="schedule",
        translation_key="schedule",
        icon="mdi:calendar-clock",
        fn_create_entity=lambda automation: automation.is_supported(FUNCTION_SCHEDULE),
        fn_isenabled=lambda automation: automation.enabled,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PowerviewConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the PowerView schedule switches."""
    pv_entry = entry.runtime_data
    if (coordinator := pv_entry.schedule_coordinator) is None:
        return

    entities: list[SwitchEntity] = []
    for automation in coordinator.data.values():
        if pv_entry.scene_data.get(automation.scene_id) is None:
            continue
        entities.extend(
            PowerViewSwitch(coordinator, pv_entry.device_info, automation, description)
            for description in SWITCHES
            if description.fn_create_entity(automation)
        )
    async_add_entities(entities)


class PowerViewSwitch(HDEntity[PowerviewScheduleUpdateCoordinator], SwitchEntity):
    """Represent a PowerView scheduled event."""

    entity_description: PowerviewSwitchDescription

    def __init__(
        self,
        coordinator: PowerviewScheduleUpdateCoordinator,
        device_info: PowerviewDeviceInfo,
        automation: Automation,
        description: PowerviewSwitchDescription,
    ) -> None:
        """Initialize the schedule switch."""
        super().__init__(
            coordinator, device_info, coordinator.hub.url, str(automation.id)
        )
        self.entity_description = description
        self._schedule_id = automation.id
        self._attr_translation_placeholders = {
            "schedule": automation.get_execution_string()
        }

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the schedule name and state."""
        if (schedule := self.coordinator.data.get(self._schedule_id)) is not None and (
            label := schedule.get_execution_string()
        ) != self.translation_placeholders["schedule"]:
            self._attr_translation_placeholders = {"schedule": label}
            self.__dict__.pop("name", None)
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Return whether the hub still reports the schedule."""
        return super().available and self._schedule_id in self.coordinator.data

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the schedule is enabled."""
        if (schedule := self.coordinator.data.get(self._schedule_id)) is not None:
            return self.entity_description.fn_isenabled(schedule)
        return None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the schedule."""
        await self.coordinator.async_set_schedule_state(self._schedule_id, True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the schedule."""
        await self.coordinator.async_set_schedule_state(self._schedule_id, False)
