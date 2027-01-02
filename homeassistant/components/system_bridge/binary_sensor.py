"""Support for System Bridge binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import CONF_PORT, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SystemBridgeConfigEntry, SystemBridgeDataUpdateCoordinator
from .data import SystemBridgeData
from .entity import SystemBridgeEntity, async_remove_gone_entities

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SystemBridgeBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Class describing System Bridge binary sensor entities."""

    value_fn: Callable[[SystemBridgeData], bool | None]
    available_fn: Callable[[SystemBridgeData], bool] = lambda _: True


def system_available(data: SystemBridgeData) -> bool:
    """Return if there is system data to read."""
    return data.system is not None


def camera_in_use(data: SystemBridgeData) -> bool | None:
    """Return if any camera is in use."""
    if data.system is not None and data.system.camera_usage is not None:
        return len(data.system.camera_usage) > 0
    return None


def services_busy(data: SystemBridgeData) -> bool:
    """Return if any service is busy."""
    if TYPE_CHECKING:
        assert data.services is not None
    return bool(data.services.busy) or any(item.busy for item in data.services.items)


def services_busy_available(data: SystemBridgeData) -> bool:
    """Return if the services data is enough to tell whether any is busy."""
    # A failed provider keeps its last busy state, so it can't be trusted.
    # Other errors can mean a busy item was left out, so they only rule out off.
    return (
        data.services is not None
        and bool(data.services.providers)
        and all(provider.error is None for provider in data.services.providers)
        and (not data.services.errors or services_busy(data))
    )


BASE_BINARY_SENSOR_TYPES: tuple[SystemBridgeBinarySensorEntityDescription, ...] = (
    SystemBridgeBinarySensorEntityDescription(
        key="camera_in_use",
        translation_key="camera_in_use",
        value_fn=camera_in_use,
        available_fn=system_available,
    ),
    SystemBridgeBinarySensorEntityDescription(
        key="locked",
        translation_key="locked",
        device_class=BinarySensorDeviceClass.LOCK,
        # The lock device class is on when unlocked
        value_fn=lambda data: (
            None
            if data.system is None or data.system.locked is None
            else not data.system.locked
        ),
        available_fn=system_available,
    ),
    SystemBridgeBinarySensorEntityDescription(
        key="pending_reboot",
        translation_key="pending_reboot",
        value_fn=lambda data: data.system.pending_reboot if data.system else None,
        available_fn=system_available,
    ),
    SystemBridgeBinarySensorEntityDescription(
        key="version_available",
        device_class=BinarySensorDeviceClass.UPDATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.system.version_newer_available if data.system else None
        ),
        available_fn=system_available,
    ),
)

BATTERY_BINARY_SENSOR_TYPES: tuple[SystemBridgeBinarySensorEntityDescription, ...] = (
    SystemBridgeBinarySensorEntityDescription(
        key="battery_is_charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda data: data.battery.is_charging if data.battery else None,
    ),
)

AC_CONNECTED_BINARY_SENSOR_TYPE = SystemBridgeBinarySensorEntityDescription(
    key="ac_connected",
    translation_key="ac_connected",
    device_class=BinarySensorDeviceClass.PLUG,
    value_fn=lambda data: data.battery.ac_connected if data.battery else None,
)

SERVICES_BUSY_BINARY_SENSOR_TYPE = SystemBridgeBinarySensorEntityDescription(
    key="services_busy",
    translation_key="services_busy",
    device_class=BinarySensorDeviceClass.RUNNING,
    value_fn=services_busy,
    available_fn=services_busy_available,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SystemBridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up System Bridge binary sensor based on a config entry."""
    coordinator = entry.runtime_data

    entities = [
        SystemBridgeBinarySensor(coordinator, description, entry.data[CONF_PORT])
        for description in BASE_BINARY_SENSOR_TYPES
    ]

    if (
        coordinator.data.battery
        and coordinator.data.battery.percentage
        and coordinator.data.battery.percentage > -1
    ):
        entities.extend(
            SystemBridgeBinarySensor(coordinator, description, entry.data[CONF_PORT])
            for description in BATTERY_BINARY_SENSOR_TYPES
        )

    # Desktops have no mains supply to report, so leave the sensor out there
    if coordinator.data.battery and coordinator.data.battery.ac_connected is not None:
        entities.append(
            SystemBridgeBinarySensor(
                coordinator, AC_CONNECTED_BINARY_SENSOR_TYPE, entry.data[CONF_PORT]
            )
        )

    async_add_entities(entities)

    has_providers: bool | None = None

    @callback
    def _async_check_services() -> None:
        """Add Busy while there is a services provider and remove it otherwise."""
        nonlocal has_providers
        # Without services data there's no telling whether there are providers
        if (services := coordinator.data.services) is None:
            return
        if has_providers == bool(services.providers):
            return
        # Entities are named after the system, so a new one waits for its data
        if services.providers and coordinator.data.system is None:
            return
        has_providers = bool(services.providers)
        if has_providers:
            async_add_entities(
                [
                    SystemBridgeBinarySensor(
                        coordinator,
                        SERVICES_BUSY_BINARY_SENSOR_TYPE,
                        entry.data[CONF_PORT],
                    )
                ]
            )
        else:
            # Also catches providers removed while Home Assistant wasn't running
            async_remove_gone_entities(
                entry, BINARY_SENSOR_DOMAIN, ("services_busy",), set()
            )

    _async_check_services()
    entry.async_on_unload(coordinator.async_add_listener(_async_check_services))


class SystemBridgeBinarySensor(SystemBridgeEntity, BinarySensorEntity):
    """Define a System Bridge binary sensor."""

    entity_description: SystemBridgeBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: SystemBridgeDataUpdateCoordinator,
        description: SystemBridgeBinarySensorEntityDescription,
        api_port: int,
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator,
            api_port,
            description.key,
        )
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Return if the binary sensor's state can be trusted."""
        return super().available and self.entity_description.available_fn(
            self.coordinator.data
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the boolean state of the binary sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
