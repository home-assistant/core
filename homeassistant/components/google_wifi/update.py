"""Support for Google Wifi/OnHub firmware updates."""

from typing import override

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoogleWifiConfigEntry
from .entity import GoogleWifiEntity

PARALLEL_UPDATES = 0  # Coordinator fetches the data

NO_UPDATE_VERSION = "0.0.0.0"

UPDATE_DESCRIPTION = UpdateEntityDescription(
    key="firmware",
    device_class=UpdateDeviceClass.FIRMWARE,
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    _: HomeAssistant,
    entry: GoogleWifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Google Wifi update entity."""
    async_add_entities([GoogleWifiUpdate(entry.runtime_data, UPDATE_DESCRIPTION)])


class GoogleWifiUpdate(GoogleWifiEntity, UpdateEntity):
    """Representation of a Google Wifi firmware update entity."""

    @property
    @override
    def installed_version(self) -> str:
        """Return the installed firmware version."""
        return self.coordinator.data.software.software_version

    @property
    @override
    def latest_version(self) -> str:
        """Return the latest available firmware version."""
        new_version = self.coordinator.data.software.update_new_version
        if new_version in ("", NO_UPDATE_VERSION):
            return self.installed_version
        return new_version
