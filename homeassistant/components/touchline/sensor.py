"""Sensor platform for the Roth Touchline controller."""

from typing import TYPE_CHECKING, override

from pytouchline_extended import TouchlineErrorCode

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TouchlineConfigEntry, TouchlineCoordinator

PARALLEL_UPDATES = 0

ERROR_CODES = {
    TouchlineErrorCode.NO_ERROR: "no_error",
    TouchlineErrorCode.HIGH_LIMIT_DEW_POINT: "high_limit_dew_point",
    TouchlineErrorCode.HIGH_LIMIT_SUPPLY_WATER: "high_limit_supply_water",
    TouchlineErrorCode.RF_COMMUNICATION_INTERRUPTED: "rf_communication_interrupted",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TouchlineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Touchline controller sensors from a config entry."""
    if TYPE_CHECKING:
        assert entry.unique_id is not None
    async_add_entities([TouchlineErrorSensor(entry.runtime_data, entry.unique_id)])


class TouchlineErrorSensor(CoordinatorEntity[TouchlineCoordinator], SensorEntity):
    """The error that the controller reports."""

    _attr_has_entity_name = True
    _attr_translation_key = "error"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = list(ERROR_CODES.values())

    def __init__(self, coordinator: TouchlineCoordinator, controller_id: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{controller_id}_error"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, controller_id)})

    @property
    @override
    def native_value(self) -> str | None:
        """Return the error, or None for a code the library does not know."""
        error_code = self.coordinator.data.controller.error_code
        if isinstance(error_code, TouchlineErrorCode):
            return ERROR_CODES[error_code]
        return None
