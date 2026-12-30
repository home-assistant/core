"""The Flexit Nordic (BACnet) integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from flexit_bacnet import FlexitBACnet

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FlexitConfigEntry, FlexitCoordinator
from .entity import FlexitEntity


@dataclass(kw_only=True, frozen=True)
class FlexitBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a Flexit binary sensor entity."""

    value_fn: Callable[[FlexitBACnet], bool | None]
    exists_fn: Callable[[FlexitBACnet], bool] = lambda _: True


SENSOR_TYPES: tuple[FlexitBinarySensorEntityDescription, ...] = (
    FlexitBinarySensorEntityDescription(
        key="air_filter_polluted",
        device_class=BinarySensorDeviceClass.PROBLEM,
        translation_key="air_filter_polluted",
        value_fn=lambda data: data.air_filter_polluted,
    ),
    FlexitBinarySensorEntityDescription(
        key="free_cooling_active",
        translation_key="free_cooling_active",
        value_fn=lambda data: data.free_cooling_active,
        exists_fn=lambda data: data.free_cooling_active is not None,
    ),
    FlexitBinarySensorEntityDescription(
        key="dehumidification_by_slope",
        translation_key="dehumidification_by_slope",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.dehumidification_by_slope,
        exists_fn=lambda data: data.dehumidification_by_slope is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FlexitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Flexit (bacnet) binary sensor from a config entry."""
    coordinator = config_entry.runtime_data

    async_add_entities(
        FlexitBinarySensor(coordinator, description)
        for description in SENSOR_TYPES
        if description.exists_fn(coordinator.data)
    )


# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


class FlexitBinarySensor(FlexitEntity, BinarySensorEntity):
    """Representation of a Flexit binary Sensor."""

    entity_description: FlexitBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: FlexitCoordinator,
        entity_description: FlexitBinarySensorEntityDescription,
    ) -> None:
        """Initialize Flexit (bacnet) sensor."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self._attr_unique_id = (
            f"{coordinator.device.serial_number}-{entity_description.key}"
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return value of binary sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
