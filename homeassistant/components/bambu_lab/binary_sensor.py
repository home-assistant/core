"""Binary sensor platform for the Bambu Lab integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aiobambulab import BambuLabClient, PrinterFeature, PrinterState

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BambuLabConfigEntry
from .entity import BambuLabEntity

# The printer pushes its state, there is nothing to limit.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class BambuLabBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe a Bambu Lab binary sensor."""

    feature: PrinterFeature
    is_on_fn: Callable[[PrinterState], bool | None]


BINARY_SENSORS: tuple[BambuLabBinarySensorEntityDescription, ...] = (
    BambuLabBinarySensorEntityDescription(
        key="door",
        device_class=BinarySensorDeviceClass.DOOR,
        entity_category=EntityCategory.DIAGNOSTIC,
        feature=PrinterFeature.DOOR_SENSOR,
        is_on_fn=lambda state: state.door_open,
    ),
    BambuLabBinarySensorEntityDescription(
        key="top_cover",
        translation_key="top_cover",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_category=EntityCategory.DIAGNOSTIC,
        feature=PrinterFeature.TOP_COVER_SENSOR,
        is_on_fn=lambda state: state.top_cover_open,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BambuLabConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors of a Bambu Lab printer."""
    client = entry.runtime_data

    async_add_entities(
        BambuLabBinarySensor(client, description)
        for description in BINARY_SENSORS
        if description.feature in client.features
    )


class BambuLabBinarySensor(BambuLabEntity, BinarySensorEntity):
    """A binary sensor of a Bambu Lab printer."""

    entity_description: BambuLabBinarySensorEntityDescription

    def __init__(
        self,
        client: BambuLabClient,
        description: BambuLabBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(client)
        self.entity_description = description
        self._attr_unique_id = f"{client.serial}_{description.key}"

    @override
    @property
    def is_on(self) -> bool | None:
        """Return whether the binary sensor is on."""
        return self.entity_description.is_on_fn(self._client.state)
