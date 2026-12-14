"""Number platform for the Seafile integration."""

from typing import override

from aioseafile import HISTORY_KEEP_DAYS_NONE, LibraryHistoryMode

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_LIBRARY_ID, SUBENTRY_TYPE_LIBRARY
from .coordinator import SeafileConfigEntry
from .entity import SeafileEntity

PARALLEL_UPDATES = 0

HISTORY_DAYS_DESCRIPTION = NumberEntityDescription(
    key="history_days",
    translation_key="history_days",
    device_class=NumberDeviceClass.DURATION,
    entity_category=EntityCategory.CONFIG,
    native_min_value=1,
    native_max_value=3650,
    native_step=1,
    native_unit_of_measurement=UnitOfTime.DAYS,
    mode=NumberMode.BOX,
)

# Files are only deleted when auto deletion is enabled in seafevents.conf,
# which the API doesn't expose.
AUTO_DELETE_DAYS_DESCRIPTION = NumberEntityDescription(
    key="auto_delete_days",
    translation_key="auto_delete_days",
    device_class=NumberDeviceClass.DURATION,
    entity_category=EntityCategory.CONFIG,
    entity_registry_enabled_default=False,
    native_min_value=0,
    native_max_value=3650,
    native_step=1,
    native_unit_of_measurement=UnitOfTime.DAYS,
    mode=NumberMode.BOX,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SeafileConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Seafile numbers."""
    coordinator = entry.runtime_data
    history_subentry_ids: set[str] = set()
    auto_delete_subentry_ids: set[str] = set()

    @callback
    def _async_add_numbers() -> None:
        """Add the numbers of each library whose settings the account can change."""
        for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_LIBRARY):
            library_id = subentry.data[CONF_LIBRARY_ID]
            numbers: list[NumberEntity] = []
            if (
                subentry.subentry_id not in history_subentry_ids
                and library_id in coordinator.data.history_limits
            ):
                history_subentry_ids.add(subentry.subentry_id)
                numbers.append(
                    SeafileHistoryDaysNumber(
                        coordinator, subentry, HISTORY_DAYS_DESCRIPTION
                    )
                )
            if (
                subentry.subentry_id not in auto_delete_subentry_ids
                and library_id in coordinator.data.auto_delete_days
            ):
                auto_delete_subentry_ids.add(subentry.subentry_id)
                numbers.append(
                    SeafileAutoDeleteDaysNumber(
                        coordinator, subentry, AUTO_DELETE_DAYS_DESCRIPTION
                    )
                )
            if numbers:
                async_add_entities(numbers, config_subentry_id=subentry.subentry_id)

    _async_add_numbers()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_numbers))


class SeafileHistoryDaysNumber(SeafileEntity, NumberEntity):
    """Set for how many days a Seafile library keeps its history."""

    @property
    @override
    def available(self) -> bool:
        """Return if the library keeps a period of history."""
        return (
            super().available
            and LibraryHistoryMode.from_keep_days(
                self.coordinator.data.history_limits.get(
                    self.library_id, HISTORY_KEEP_DAYS_NONE
                )
            )
            is LibraryHistoryMode.LIMITED
        )

    @property
    @override
    def native_value(self) -> int:
        """Return the days of history the library keeps."""
        return self.coordinator.data.history_limits[self.library_id]

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change the days of history the library keeps."""
        await self.coordinator.async_set_history_limit(self.library_id, int(value))


class SeafileAutoDeleteDaysNumber(SeafileEntity, NumberEntity):
    """Set after how many days unchanged files are deleted from a Seafile library."""

    @property
    @override
    def available(self) -> bool:
        """Return if the auto-delete days of the library are known."""
        return (
            super().available
            and self.library_id in self.coordinator.data.auto_delete_days
        )

    @property
    @override
    def native_value(self) -> int:
        """Return after how many days unchanged files are deleted, 0 is never."""
        return self.coordinator.data.auto_delete_days[self.library_id]

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change after how many days unchanged files are deleted."""
        await self.coordinator.async_set_auto_delete_days(self.library_id, int(value))
