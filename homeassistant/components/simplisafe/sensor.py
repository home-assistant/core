"""Support for SimpliSafe sensors."""

from typing import TYPE_CHECKING, Any, cast, override

from simplipy.device import DeviceTypes
from simplipy.device.camera import Camera
from simplipy.device.sensor.v3 import SensorV3
from simplipy.system.v3 import SystemV3

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SimpliSafe, SimpliSafeConfigEntry
from .const import LOGGER
from .entity import SimpliSafeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SimpliSafeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up SimpliSafe sensors based on a config entry."""
    simplisafe = entry.runtime_data
    sensors: list[SensorEntity] = []

    for system in simplisafe.systems.values():
        if system.version == 2:
            LOGGER.warning("Skipping sensor setup for V2 system: %s", system.system_id)
            continue

        if TYPE_CHECKING:
            assert isinstance(system, SystemV3)
        sensors.extend(
            SimplisafeFreezeSensor(simplisafe, system, cast(SensorV3, sensor))
            for sensor in system.sensors.values()
            if sensor.type is DeviceTypes.TEMPERATURE
        )
        # Battery-powered cameras (such as the outdoor camera) report a history
        # of battery readings; mains-powered cameras report an empty list:
        sensors.extend(
            SimpliSafeCameraBatterySensor(simplisafe, system, camera)
            for camera in system.cameras.values()
            if _get_battery_readings(camera)
        )

    async_add_entities(sensors)


class SimplisafeFreezeSensor(SimpliSafeEntity, SensorEntity):
    """Define a SimpliSafe freeze sensor entity."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, simplisafe: SimpliSafe, system: SystemV3, sensor: SensorV3
    ) -> None:
        """Initialize."""
        super().__init__(simplisafe, system, device=sensor)

        self._device: SensorV3

    @callback
    @override
    def async_update_from_rest_api(self) -> None:
        """Update the entity with the provided REST API data."""
        self._attr_native_value = self._device.temperature


def _get_battery_readings(camera: Camera) -> list[tuple[int, int]]:
    """Return a camera's valid [timestamp, percent] battery readings."""
    readings = camera.camera_settings.get("admin", {}).get("battery")
    if not isinstance(readings, list):
        return []
    return [
        (timestamp, level)
        for reading in readings
        if isinstance(reading, list)
        and len(reading) == 2
        and _is_number(timestamp := reading[0])
        and _is_number(level := reading[1])
    ]


def _is_number(value: Any) -> bool:
    """Return whether a value is an int or float (but not a bool)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class SimpliSafeCameraBatterySensor(SimpliSafeEntity, SensorEntity):
    """Define a SimpliSafe camera battery level sensor entity."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, simplisafe: SimpliSafe, system: SystemV3, camera: Camera
    ) -> None:
        """Initialize."""
        super().__init__(simplisafe, system, device=camera)

        self._attr_unique_id = f"{camera.serial}-battery_level"
        self._device: Camera

    @callback
    @override
    def async_update_from_rest_api(self) -> None:
        """Update the entity with the provided REST API data."""
        if readings := _get_battery_readings(self._device):
            # The newest reading is the one with the latest timestamp:
            self._attr_native_value = max(readings)[1]
        else:
            self._attr_native_value = None
