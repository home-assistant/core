"""Base entity for the zamg integration."""

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_STATION_ID, DOMAIN, MANUFACTURER_URL
from .coordinator import ZamgDataUpdateCoordinator


class ZamgEntity(CoordinatorEntity[ZamgDataUpdateCoordinator]):
    """Base entity for a GeoSphere Austria weather station."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(self, coordinator: ZamgDataUpdateCoordinator, **kwargs: Any) -> None:
        """Initialize the entity, passing kwargs on to the platform entity."""
        super().__init__(coordinator, **kwargs)
        entry = coordinator.config_entry
        self.station_id: str = entry.data[CONF_STATION_ID]
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, self.station_id)},
            manufacturer=ATTRIBUTION,
            configuration_url=MANUFACTURER_URL,
            name=entry.title,
        )
