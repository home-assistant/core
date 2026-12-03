"""Support for YoLink Device."""

from abc import abstractmethod
from typing import override

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import YoLinkConfigEntry, YoLinkCoordinator


class YoLinkEntity(CoordinatorEntity[YoLinkCoordinator]):
    """YoLink Device Basic Entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        config_entry: YoLinkConfigEntry,
        coordinator: YoLinkCoordinator,
    ) -> None:
        """Init YoLink Entity."""
        super().__init__(coordinator)
        self.config_entry = config_entry

    @property
    def device_id(self) -> str:
        """Return the device id of the YoLink device."""
        return self.coordinator.device.id

    def _unique_id(self, suffix: str = "") -> str:
        """Return the unique ID for the entity."""
        return f"{self.coordinator.device.id}{suffix}"

    @property
    @override
    def available(self) -> bool:
        """Return whether the device is available."""
        return super().available and self.coordinator.device.is_online()

    @override
    async def async_added_to_hass(self) -> None:
        """Update state."""
        await super().async_added_to_hass()
        return self._handle_coordinator_update()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update state."""
        data = self.coordinator.data
        if self.coordinator.last_update_success and data:
            self.update_entity_state(data)
        else:
            self.async_write_ha_state()

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info for HA."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.device.id)},
            manufacturer=MANUFACTURER,
            model=self.coordinator.device.type,
            model_id=self.coordinator.device.model_name,
            name=self.coordinator.device.name,
        )

    @callback
    @abstractmethod
    def update_entity_state(self, state: dict) -> None:
        """Parse and update entity state, should be overridden."""
