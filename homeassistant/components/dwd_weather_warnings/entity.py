"""Base entity for the DWD Weather Warnings integration."""

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DwdWeatherWarningsCoordinator


class DwdWeatherWarningsEntity(CoordinatorEntity[DwdWeatherWarningsCoordinator]):
    """Base entity for DWD Weather Warnings."""

    _attr_attribution = "Data provided by DWD"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DwdWeatherWarningsCoordinator,
        unique_id: str,
    ) -> None:
        """Initialize a DWD Weather Warnings entity."""
        super().__init__(coordinator)

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            name=coordinator.api.warncell_name,
            entry_type=DeviceEntryType.SERVICE,
        )
