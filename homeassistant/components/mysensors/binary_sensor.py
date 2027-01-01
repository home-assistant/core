"""Support for MySensors binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from mysensors.const_24 import Presentation, SetReq

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import MySensorsChildEntity
from .models import MySensorsConfigEntry, MySensorsDiscoverySchema


@dataclass(frozen=True)
class MySensorsBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a MySensors binary sensor entity."""

    is_on: Callable[[int, dict[int, str]], bool] = lambda value_type, values: (
        values[value_type] == "1"
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MySensorsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up this platform for a specific ConfigEntry(==Gateway)."""
    config_entry.runtime_data.add_entities[Platform.BINARY_SENSOR] = async_add_entities


class MySensorsBinarySensor(MySensorsChildEntity, BinarySensorEntity):
    """Representation of a MySensors binary sensor child node."""

    entity_description: MySensorsBinarySensorDescription

    @property
    @override
    def is_on(self) -> bool:
        """Return True if the binary sensor is on."""
        return self.entity_description.is_on(self.value_type, self._child.values)


DISCOVERY_SCHEMAS: list[MySensorsDiscoverySchema] = [
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_DOOR",
            device_class=BinarySensorDeviceClass.DOOR,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_DOOR}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_MOTION",
            device_class=BinarySensorDeviceClass.MOTION,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_MOTION}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_SMOKE",
            device_class=BinarySensorDeviceClass.SMOKE,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_SMOKE}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_SPRINKLER",
            device_class=BinarySensorDeviceClass.SAFETY,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_SPRINKLER}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_WATER_LEAK",
            device_class=BinarySensorDeviceClass.SAFETY,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_WATER_LEAK}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_SOUND",
            device_class=BinarySensorDeviceClass.SOUND,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_SOUND}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_VIBRATION",
            device_class=BinarySensorDeviceClass.VIBRATION,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_VIBRATION}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MySensorsBinarySensorDescription(
            key="S_MOISTURE",
            device_class=BinarySensorDeviceClass.MOISTURE,
        ),
        entity_class=MySensorsBinarySensor,
        child_types=frozenset({Presentation.S_MOISTURE}),
        primary_value_types=(SetReq.V_TRIPPED,),
    ),
]
