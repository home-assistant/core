"""Select platform for the Seafile integration."""

from typing import override

from aioseafile import (
    HISTORY_KEEP_DAYS_ALL,
    HISTORY_KEEP_DAYS_DEFAULT,
    HISTORY_KEEP_DAYS_NONE,
    LibraryHistoryMode,
)

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_LIBRARY_ID, SUBENTRY_TYPE_LIBRARY
from .coordinator import SeafileConfigEntry
from .entity import SeafileEntity

PARALLEL_UPDATES = 0

KEEP_DAYS_BY_MODE = {
    LibraryHistoryMode.KEEP_ALL: HISTORY_KEEP_DAYS_ALL,
    LibraryHistoryMode.KEEP_NONE: HISTORY_KEEP_DAYS_NONE,
    LibraryHistoryMode.LIMITED: HISTORY_KEEP_DAYS_DEFAULT,
}

HISTORY_DESCRIPTION = SelectEntityDescription(
    key="history",
    translation_key="history",
    entity_category=EntityCategory.CONFIG,
    options=[mode.value for mode in LibraryHistoryMode],
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SeafileConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Seafile selects."""
    coordinator = entry.runtime_data
    added_subentry_ids: set[str] = set()

    @callback
    def _async_add_history_selects() -> None:
        """Add a select for each library that has a history limit."""
        for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_LIBRARY):
            # Only libraries the account owns or administers have a history limit.
            if (
                subentry.subentry_id in added_subentry_ids
                or subentry.data[CONF_LIBRARY_ID] not in coordinator.data.history_limits
            ):
                continue
            added_subentry_ids.add(subentry.subentry_id)
            async_add_entities(
                [SeafileHistorySelect(coordinator, subentry, HISTORY_DESCRIPTION)],
                config_subentry_id=subentry.subentry_id,
            )

    _async_add_history_selects()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_history_selects))


class SeafileHistorySelect(SeafileEntity, SelectEntity):
    """Select how much history a Seafile library keeps."""

    @property
    @override
    def available(self) -> bool:
        """Return if the history setting of the library is known."""
        return (
            super().available
            and self.library_id in self.coordinator.data.history_limits
        )

    @property
    @override
    def current_option(self) -> str:
        """Return the history mode of the library."""
        return LibraryHistoryMode.from_keep_days(
            self.coordinator.data.history_limits[self.library_id]
        )

    @override
    async def async_select_option(self, option: str) -> None:
        """Change how much history the library keeps."""
        if option == self.current_option == LibraryHistoryMode.LIMITED:
            return
        await self.coordinator.async_set_history_limit(
            self.library_id, KEEP_DAYS_BY_MODE[LibraryHistoryMode(option)]
        )
