"""Support for JustNimbus binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

import justnimbus

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import JustNimbusConfigEntry, JustNimbusLocalCoordinator
from .entity import JustNimbusEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class JustNimbusBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a JustNimbus local binary sensor entity."""

    value_fn: Callable[[justnimbus.JustNimbusLocalModel], bool | None]


BINARY_SENSOR_TYPES: tuple[JustNimbusBinarySensorEntityDescription, ...] = (
    JustNimbusBinarySensorEntityDescription(
        key="pump_active",
        translation_key="pump_active",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda data: data.pump_active,
    ),
    JustNimbusBinarySensorEntityDescription(
        key="valve_in_active",
        translation_key="valve_in_active",
        device_class=BinarySensorDeviceClass.OPENING,
        value_fn=lambda data: data.valve_in_active,
    ),
    JustNimbusBinarySensorEntityDescription(
        key="valve_out_active",
        translation_key="valve_out_active",
        device_class=BinarySensorDeviceClass.OPENING,
        value_fn=lambda data: data.valve_out_active,
    ),
    JustNimbusBinarySensorEntityDescription(
        key="overflow",
        translation_key="overflow",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda data: data.overflow,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JustNimbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up JustNimbus binary sensors."""
    coordinator = entry.runtime_data
    if not isinstance(coordinator, JustNimbusLocalCoordinator):
        return

    async_add_entities(
        JustNimbusBinarySensor(description=description, coordinator=coordinator)
        for description in BINARY_SENSOR_TYPES
    )


class JustNimbusBinarySensor(
    JustNimbusEntity[justnimbus.JustNimbusLocalModel], BinarySensorEntity
):
    """Implementation of a JustNimbus binary sensor."""

    entity_description: JustNimbusBinarySensorEntityDescription

    def __init__(
        self,
        *,
        description: JustNimbusBinarySensorEntityDescription,
        coordinator: JustNimbusLocalCoordinator,
    ) -> None:
        """Initialize the binary sensor."""
        self.entity_description = description
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.device_id}_{description.key}"

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.value_fn(self.coordinator.data)
