"""Outside temperature sensor for Fujitsu FGlair HVAC systems."""

from typing import override

from ayla_iot_unofficial.fujitsu_hvac import FujitsuHVAC

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FGLairConfigEntry, FGLairCoordinator
from .entity import FGLairEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FGLairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one Fujitsu HVAC device."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _add_new_devices() -> None:
        new_devices = [
            device
            for serial, device in coordinator.data.items()
            if serial not in known_devices
        ]
        known_devices.update(device.device_serial_number for device in new_devices)
        async_add_entities(
            FGLairOutsideTemperature(coordinator, device)
            for device in new_devices
            if device.outdoor_temperature is not None
        )

    _add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_devices))


class FGLairOutsideTemperature(FGLairEntity, SensorEntity):
    """Entity representing outside temperature.

    Sensed by the outside unit of a Fujitsu Heatpump.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "fglair_outside_temp"

    def __init__(self, coordinator: FGLairCoordinator, device: FujitsuHVAC) -> None:
        """Store the representation of the device."""
        super().__init__(coordinator, device)
        self._attr_unique_id = f"{device.device_serial_number}_outside_temperature"

    @property
    @override
    def native_value(self) -> float | None:
        """Return the sensed outdoor temperature un celsius."""
        return self.device.outdoor_temperature  # type: ignore[no-any-return]
