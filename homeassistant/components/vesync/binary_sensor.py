"""Binary Sensor for VeSync."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any, override

from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import DeviceStatus, DryingModes, HumidifierFeatures
from pyvesync.device_container import DeviceContainer

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import is_air_fryer, is_humidifier, is_purifier, rgetattr
from .const import VS_DISCOVERY
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VeSyncBinarySensorEntityDescription(BinarySensorEntityDescription):
    """A class that describes custom binary sensor entities."""

    is_on: Callable[[VeSyncBaseDevice[Any]], bool | None]
    exists_fn: Callable[[VeSyncBaseDevice[Any]], bool] = lambda _: True


def _light_detected(device: VeSyncBaseDevice[Any]) -> bool | None:
    """Return whether the room is lit, or None without a current reading."""
    # The device keeps its last reading while light detection is off
    if device.state.light_detection_switch != DeviceStatus.ON:
        return None
    # The reading is on in a dark room
    if device.state.light_detection_status == DeviceStatus.ON:
        return False
    if device.state.light_detection_status == DeviceStatus.OFF:
        return True
    return None


SENSOR_DESCRIPTIONS: tuple[VeSyncBinarySensorEntityDescription, ...] = (
    VeSyncBinarySensorEntityDescription(
        key="water_lacks",
        translation_key="water_lacks",
        is_on=lambda device: device.state.water_lacks,
        device_class=BinarySensorDeviceClass.PROBLEM,
        exists_fn=lambda device: rgetattr(device, "state.water_lacks") is not None,
    ),
    VeSyncBinarySensorEntityDescription(
        key="details.water_tank_lifted",
        translation_key="water_tank_lifted",
        is_on=lambda device: device.state.water_tank_lifted,
        device_class=BinarySensorDeviceClass.PROBLEM,
        exists_fn=(
            lambda device: rgetattr(device, "state.water_tank_lifted") is not None
        ),
    ),
    VeSyncBinarySensorEntityDescription(
        key="sync_chambers",
        translation_key="sync_chambers",
        is_on=lambda device: device.state.sync_chambers,
        exists_fn=lambda device: is_air_fryer(device) and device.is_dual_chamber,
    ),
    VeSyncBinarySensorEntityDescription(
        key="light_detection_status",
        translation_key="ambient_light",
        device_class=BinarySensorDeviceClass.LIGHT,
        is_on=_light_detected,
        exists_fn=lambda device: (
            is_purifier(device) and device.supports_light_detection
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VeSyncBinarySensorEntityDescription(
        key="drying",
        translation_key="drying",
        is_on=lambda device: device.state.drying_mode_status == DryingModes.RUNNING,
        device_class=BinarySensorDeviceClass.RUNNING,
        exists_fn=lambda device: (
            is_humidifier(device) and HumidifierFeatures.DRYING_MODE in device.features
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: VesyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary_sensor platform."""

    coordinator = config_entry.runtime_data

    @callback
    def discover(devices: list[VeSyncBaseDevice[Any]]) -> None:
        """Add new devices to platform."""
        _setup_entities(devices, async_add_entities, coordinator)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass, VS_DISCOVERY.format(config_entry.entry_id), discover
        )
    )

    _setup_entities(
        config_entry.runtime_data.manager.devices, async_add_entities, coordinator
    )


@callback
def _setup_entities(
    devices: DeviceContainer | list[VeSyncBaseDevice[Any]],
    async_add_entities: AddConfigEntryEntitiesCallback,
    coordinator: VeSyncDataCoordinator,
) -> None:
    """Add entity."""
    async_add_entities(
        (
            VeSyncBinarySensor(dev, description, coordinator)
            for dev in devices
            for description in SENSOR_DESCRIPTIONS
            if description.exists_fn(dev)
        ),
    )


class VeSyncBinarySensor(BinarySensorEntity, VeSyncBaseEntity[VeSyncBaseDevice[Any]]):
    """Vesync binary sensor class."""

    entity_description: VeSyncBinarySensorEntityDescription

    def __init__(
        self,
        device: VeSyncBaseDevice[Any],
        description: VeSyncBinarySensorEntityDescription,
        coordinator: VeSyncDataCoordinator,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{super().unique_id}-{description.key}"

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.is_on(self.device)
