"""Platform for Kostal Plenticore select widgets."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PlenticoreConfigEntry, SelectDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PlenticoreSelectEntityDescription(SelectEntityDescription):
    """A class that describes plenticore select entities."""

    module_id: str
    # Setting that is enabled for each option, None if no setting is enabled
    option_data_ids: dict[str, str | None]


SELECT_SETTINGS_DATA = [
    PlenticoreSelectEntityDescription(
        module_id="devices:local",
        key="battery_charge",
        translation_key="battery_charging_usage_mode",
        option_data_ids={
            "none": None,
            "smart_battery_control": "Battery:SmartBatteryControl:Enable",
            "time_control": "Battery:TimeControl:Enable",
        },
    )
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlenticoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add kostal plenticore Select widget."""
    plenticore = entry.runtime_data

    available_settings_data = await plenticore.client.get_settings()
    select_data_update_coordinator = SelectDataUpdateCoordinator(
        hass, entry, _LOGGER, "Settings Data", timedelta(seconds=30), plenticore
    )

    entities = []
    for description in SELECT_SETTINGS_DATA:
        if description.module_id not in available_settings_data:
            continue
        needed_data_ids = {
            data_id
            for data_id in description.option_data_ids.values()
            if data_id is not None
        }
        available_data_ids = {
            setting.id for setting in available_settings_data[description.module_id]
        }
        if not needed_data_ids <= available_data_ids:
            continue
        entities.append(
            PlenticoreDataSelect(
                select_data_update_coordinator,
                description,
                entry_id=entry.entry_id,
                device_info=plenticore.device_info,
            )
        )

    async_add_entities(entities)


class PlenticoreDataSelect(
    CoordinatorEntity[SelectDataUpdateCoordinator], SelectEntity
):
    """Representation of a Plenticore Select."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    entity_description: PlenticoreSelectEntityDescription

    def __init__(
        self,
        coordinator: SelectDataUpdateCoordinator,
        description: PlenticoreSelectEntityDescription,
        entry_id: str,
        device_info: DeviceInfo,
    ) -> None:
        """Create a new Select Entity for Plenticore process data."""
        super().__init__(coordinator)
        self.entity_description = description
        self.entry_id = entry_id
        self.module_id = description.module_id
        self.data_id = description.key
        self._attr_device_info = device_info
        self._attr_unique_id = f"{entry_id}_{description.module_id}"
        self._attr_options = list(description.option_data_ids)
        self._data_ids = [
            data_id
            for data_id in description.option_data_ids.values()
            if data_id is not None
        ]
        self._options_by_data_id = {
            data_id: option for option, data_id in description.option_data_ids.items()
        }

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            super().available
            and self.coordinator.data is not None
            and self.module_id in self.coordinator.data
            and self.data_id in self.coordinator.data[self.module_id]
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register this entity on the Update Coordinator."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.start_fetch_data(
                self.module_id, self.data_id, self._data_ids
            )
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unregister this entity from the Update Coordinator."""
        self.coordinator.stop_fetch_data(self.module_id, self.data_id, self._data_ids)
        await super().async_will_remove_from_hass()

    @override
    async def async_select_option(self, option: str) -> None:
        """Update the current selected option."""
        for data_id in self._data_ids:
            await self.coordinator.async_write_data(self.module_id, {data_id: "0"})
        if (
            enabled_data_id := self.entity_description.option_data_ids[option]
        ) is not None:
            await self.coordinator.async_write_data(
                self.module_id, {enabled_data_id: "1"}
            )
        self.async_write_ha_state()

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        if self.available:
            # The coordinator reports "None" if no option setting is enabled
            data_id = self.coordinator.data[self.module_id][self.data_id]
            return self._options_by_data_id.get(None if data_id == "None" else data_id)

        return None
