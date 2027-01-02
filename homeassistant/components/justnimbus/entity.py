"""Base Entity for JustNimbus sensors."""

from typing import override

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import JustNimbusBaseCoordinator, JustNimbusModelData


class JustNimbusEntity[_DataT: JustNimbusModelData](
    CoordinatorEntity[JustNimbusBaseCoordinator[_DataT]],
):
    """Defines a base JustNimbus entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        coordinator: JustNimbusBaseCoordinator[_DataT],
    ) -> None:
        """Initialize the JustNimbus entity."""
        super().__init__(coordinator=coordinator)
        self._attr_device_info = coordinator.device_info

    @property
    @override
    def available(self) -> bool:
        """Return device availability."""
        return super().available and self.coordinator.data is not None
