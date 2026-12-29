"""Support for Google Wifi/OnHub binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from googlewifiapi import GoogleWifiStatus

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoogleWifiConfigEntry
from .const import ATTR_STATUS
from .entity import GoogleWifiEntity

PARALLEL_UPDATES = 0  # Coordinator fetches the data


@dataclass(frozen=True, kw_only=True)
class GoogleWifiBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes Google Wifi binary sensor entity."""

    value_fn: Callable[[GoogleWifiStatus], bool]


BINARY_SENSOR_TYPES: tuple[GoogleWifiBinarySensorEntityDescription, ...] = (
    GoogleWifiBinarySensorEntityDescription(
        key=ATTR_STATUS,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda status: status.wan.online,
    ),
)


async def async_setup_entry(
    _: HomeAssistant,
    entry: GoogleWifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Google Wifi binary sensors."""
    coordinator = entry.runtime_data

    async_add_entities(
        GoogleWifiBinarySensor(coordinator, description)
        for description in BINARY_SENSOR_TYPES
    )


class GoogleWifiBinarySensor(GoogleWifiEntity, BinarySensorEntity):
    """Representation of a Google Wifi binary sensor."""

    # pyrefly: ignore[bad-override-mutable-attribute]
    entity_description: GoogleWifiBinarySensorEntityDescription

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the binary sensor is on."""
        return self.entity_description.value_fn(self.coordinator.data)
