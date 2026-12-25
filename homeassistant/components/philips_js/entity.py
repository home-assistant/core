"""Base Philips js entity."""

from typing import override

from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    UpdateFailedUnreachable,
)

from .coordinator import PhilipsTVDataUpdateCoordinator


class PhilipsJsEntity(CoordinatorEntity[PhilipsTVDataUpdateCoordinator]):
    """Base Philips js entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: PhilipsTVDataUpdateCoordinator,
    ) -> None:
        """Initialize light."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available, an unreachable TV can still be turned on."""
        return super().available or isinstance(
            self.coordinator.last_exception, UpdateFailedUnreachable
        )
