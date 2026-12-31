"""Base entity for the London Air integration."""

from typing import override

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import ChildDeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import LondonAirCoordinator


class SitePollutantEntity(CoordinatorEntity[LondonAirCoordinator]):
    """Base class for per-site pollutant entities."""

    _attr_has_entity_name = True
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: LondonAirCoordinator,
        name: str,
        site_code: str,
        site_name: str,
        code: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._name = name
        self._site_code = site_code
        self._site_name = site_name
        self._code = code

    @property
    @override
    def device_info(self) -> ChildDeviceInfo:
        """Return the child device for the monitoring site."""
        return ChildDeviceInfo(
            identifiers={(DOMAIN, f"{self._name}_{self._site_code}")},
            name=self._site_name,
            parent_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, self._name),
                config_entry_id=self.coordinator.config_entry.entry_id,
            ),
        )
