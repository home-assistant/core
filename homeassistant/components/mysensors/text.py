"""Provide a text platform for MySensors."""

from typing import override

from mysensors.const_24 import Presentation, SetReq

from homeassistant.components.text import TextEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import MySensorsChildEntity
from .models import MySensorsConfigEntry, MySensorsDiscoverySchema


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MySensorsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up this platform for a specific ConfigEntry(==Gateway)."""
    config_entry.runtime_data.add_entities[Platform.TEXT] = async_add_entities


class MySensorsText(MySensorsChildEntity, TextEntity):
    """Representation of the value of a MySensors Text child node."""

    _attr_native_max = 25

    @property
    @override
    def native_value(self) -> str | None:
        """Return the value reported by the text."""
        return self._values.get(self.value_type)

    @override
    async def async_set_value(self, value: str) -> None:
        """Change the value."""
        self.gateway.set_child_value(
            self.node_id, self.child_id, self.value_type, value, ack=1
        )


DISCOVERY_SCHEMAS: list[MySensorsDiscoverySchema] = [
    MySensorsDiscoverySchema(
        platform=Platform.TEXT,
        entity_class=MySensorsText,
        child_types=frozenset({Presentation.S_INFO}),
        primary_value_types=(SetReq.V_TEXT,),
    ),
]
