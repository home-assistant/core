"""Flume binary sensors."""

from dataclasses import dataclass
from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    FLUME_TYPE_BRIDGE,
    FLUME_TYPE_SENSOR,
    NOTIFICATION_HIGH_FLOW,
    NOTIFICATION_LEAK_DETECTED,
)
from .coordinator import (
    FlumeConfigEntry,
    FlumeDeviceConnectionUpdateCoordinator,
    FlumeNotificationDataUpdateCoordinator,
)
from .entity import FlumeEntity

BINARY_SENSOR_DESCRIPTION_CONNECTED = BinarySensorEntityDescription(
    key="connected", device_class=BinarySensorDeviceClass.CONNECTIVITY
)

BINARY_SENSOR_DESCRIPTION_LOW_BATTERY = BinarySensorEntityDescription(
    key="low_battery",
    entity_category=EntityCategory.DIAGNOSTIC,
    device_class=BinarySensorDeviceClass.BATTERY,
)

# Levels reported by the devices endpoint. Unlisted values map to unknown
# rather than to a healthy battery.
BATTERY_LEVEL_IS_LOW = {"low": True, "medium": False, "high": False}


@dataclass(frozen=True, kw_only=True)
class FlumeBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a binary sensor entity."""

    event_rule: str


FLUME_BINARY_NOTIFICATION_SENSORS: tuple[FlumeBinarySensorEntityDescription, ...] = (
    FlumeBinarySensorEntityDescription(
        key="leak",
        translation_key="leak",
        entity_category=EntityCategory.DIAGNOSTIC,
        event_rule=NOTIFICATION_LEAK_DETECTED,
    ),
    FlumeBinarySensorEntityDescription(
        key="flow",
        translation_key="flow",
        entity_category=EntityCategory.DIAGNOSTIC,
        event_rule=NOTIFICATION_HIGH_FLOW,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FlumeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Flume binary sensor.."""
    flume_domain_data = config_entry.runtime_data

    flume_entity_list: list[
        FlumeNotificationBinarySensor
        | FlumeConnectionBinarySensor
        | FlumeLowBatteryBinarySensor
    ] = []

    connection_coordinator = FlumeDeviceConnectionUpdateCoordinator(
        hass=hass, config_entry=config_entry
    )
    notification_coordinator = flume_domain_data.notifications_coordinator
    for device in flume_domain_data.devices:
        if device.id is None or not device.location or not device.location.name:
            continue
        device_id = str(device.id)
        device_location_name = device.location.name

        connection_sensor = FlumeConnectionBinarySensor(
            coordinator=connection_coordinator,
            description=BINARY_SENSOR_DESCRIPTION_CONNECTED,
            device_id=device_id,
            location_name=device_location_name,
            is_bridge=(device.type == FLUME_TYPE_BRIDGE),
        )

        flume_entity_list.append(connection_sensor)

        if device.type != FLUME_TYPE_SENSOR:
            continue

        flume_entity_list.append(
            FlumeLowBatteryBinarySensor(
                coordinator=connection_coordinator,
                description=BINARY_SENSOR_DESCRIPTION_LOW_BATTERY,
                device_id=device_id,
                location_name=device_location_name,
            )
        )

        # Build notification sensors
        flume_entity_list.extend(
            [
                FlumeNotificationBinarySensor(
                    coordinator=notification_coordinator,
                    description=description,
                    device_id=device_id,
                    location_name=device_location_name,
                )
                for description in FLUME_BINARY_NOTIFICATION_SENSORS
            ]
        )

    async_add_entities(flume_entity_list)


class FlumeNotificationBinarySensor(
    FlumeEntity[FlumeNotificationDataUpdateCoordinator], BinarySensorEntity
):
    """Binary sensor class."""

    entity_description: FlumeBinarySensorEntityDescription

    @property
    @override
    def is_on(self) -> bool:
        """Return on state."""
        return (
            self.coordinator.data is not None
            and (self.device_id, self.entity_description.event_rule)
            in self.coordinator.data
        )


class FlumeLowBatteryBinarySensor(
    FlumeEntity[FlumeDeviceConnectionUpdateCoordinator], BinarySensorEntity
):
    """Binary sensor class for the sensor battery level."""

    @property
    @override
    def is_on(self) -> bool | None:
        """Return True when the device reports a low battery."""
        device = self.coordinator.data.get(self.device_id)
        if device is None or device.battery_level is None:
            return None
        return BATTERY_LEVEL_IS_LOW.get(device.battery_level)


class FlumeConnectionBinarySensor(
    FlumeEntity[FlumeDeviceConnectionUpdateCoordinator], BinarySensorEntity
):
    """Binary Sensor class for WIFI Connection status."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    @override
    def is_on(self) -> bool | None:
        """Return connection status."""
        device = self.coordinator.data.get(self.device_id)
        return device.connected if device is not None else None
