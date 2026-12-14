"""Binary sensor support for Google Wifi."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import CONF_ENTITY_NAMESPACE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import GoogleWifiConfigEntry
from .const import ATTR_STATUS, DOMAIN
from .coordinator import GoogleWifiCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoogleWifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Google Wifi binary sensor."""
    entity_registry = er.async_get(hass)

    if entity_id := entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{entry.entry_id}_{ATTR_STATUS}"
    ):
        entity_registry.async_remove(entity_id)

    async_add_entities([GoogleWifiBinarySensor(entry.runtime_data)])


class GoogleWifiBinarySensor(
    CoordinatorEntity[GoogleWifiCoordinator], BinarySensorEntity
):
    """Representation of Google Wifi connectivity."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: GoogleWifiCoordinator) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self._attr_name = f"{coordinator.config_entry.title} Status"
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{ATTR_STATUS}"

    @property
    @override
    def suggested_object_id(self) -> str | None:
        """Return the entity id, including a legacy YAML namespace."""
        if namespace := self.coordinator.config_entry.data.get(CONF_ENTITY_NAMESPACE):
            return f"{namespace} {self.coordinator.config_entry.title}_{ATTR_STATUS}"
        return super().suggested_object_id

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the router is online."""
        return self.coordinator.data.wan.online
