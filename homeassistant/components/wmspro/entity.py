"""Generic entity for the WMS WebControl pro API integration."""

from typing import override

from wmspro.destination import Destination

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, DOMAIN, MANUFACTURER
from .coordinator import WebControlProCoordinator


class WebControlProGenericEntity(CoordinatorEntity[WebControlProCoordinator]):
    """Foundation of all WMS based entities."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: WebControlProCoordinator,
        dest: Destination,
    ) -> None:
        """Initialize the entity with destination channel."""
        super().__init__(coordinator)
        dest_id_str = str(dest.id)
        self._dest = dest
        self._attr_unique_id = dest_id_str
        if self.translation_key:
            self._attr_unique_id += f"-{self.translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dest_id_str)},
            manufacturer=MANUFACTURER,
            model=dest.animationType.name,
            name=dest.name,
            serial_number=dest_id_str,
            suggested_area=dest.room.name,
            via_device_id=dr.async_get_device_id_by_identifier(
                hass,
                (DOMAIN, coordinator.config_entry.entry_id),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
            configuration_url=f"http://{dest.host}/control",
        )

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and self.coordinator.destination_available(self._dest)
