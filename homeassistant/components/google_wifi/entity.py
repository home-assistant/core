"""Base entity for the Google Wifi integration."""

from typing import override

from homeassistant.const import CONF_ENTITY_NAMESPACE
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import GoogleWifiCoordinator


class GoogleWifiEntity(CoordinatorEntity[GoogleWifiCoordinator]):
    """Representation of a Google Wifi entity."""

    def __init__(
        self,
        coordinator: GoogleWifiCoordinator,
        description: EntityDescription,
    ) -> None:
        """Initialize a Google Wifi entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_name = (
            f"{coordinator.config_entry.title} "
            f"{description.key.replace('_', ' ').title()}"
        )
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{description.key}"

    @property
    @override
    def suggested_object_id(self) -> str | None:
        """Return the entity id, including a legacy YAML namespace."""
        if namespace := self.coordinator.config_entry.data.get(CONF_ENTITY_NAMESPACE):
            return (
                f"{namespace} {self.coordinator.config_entry.title}_"
                f"{self.entity_description.key}"
            )
        return super().suggested_object_id
