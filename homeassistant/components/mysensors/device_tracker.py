"""Support for tracking MySensors devices."""

from typing import override

from mysensors.const_24 import Presentation, SetReq

from homeassistant.components.device_tracker import TrackerEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import MySensorsChildEntity
from .models import MySensorsConfigEntry, MySensorsDiscoverySchema


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MySensorsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up this platform for a specific ConfigEntry(==Gateway)."""
    config_entry.runtime_data.add_entities[Platform.DEVICE_TRACKER] = async_add_entities


class MySensorsDeviceTracker(MySensorsChildEntity, TrackerEntity):
    """Represent a MySensors device tracker."""

    @callback
    @override
    def _async_update(self) -> None:
        """Update the controller with the latest value from a device."""
        super()._async_update()
        node = self.gateway.sensors[self.node_id]
        child = node.children[self.child_id]
        position: str = child.values[self.value_type]
        latitude, longitude, _ = position.split(",")
        self._attr_latitude = float(latitude)
        self._attr_longitude = float(longitude)


DISCOVERY_SCHEMAS: list[MySensorsDiscoverySchema] = [
    MySensorsDiscoverySchema(
        platform=Platform.DEVICE_TRACKER,
        entity_class=MySensorsDeviceTracker,
        child_types=frozenset({Presentation.S_GPS}),
        primary_value_types=(SetReq.V_POSITION,),
    ),
]
