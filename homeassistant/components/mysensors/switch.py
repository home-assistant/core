"""Support for MySensors switches."""

from typing import Any, override

from mysensors.const_24 import Presentation, SetReq

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, Platform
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
    config_entry.runtime_data.add_entities[Platform.SWITCH] = async_add_entities


class MySensorsSwitch(MySensorsChildEntity, SwitchEntity):
    """Representation of the value of a MySensors Switch child node."""

    @property
    @override
    def is_on(self) -> bool:
        """Return True if switch is on."""
        return self._values.get(self.value_type) == STATE_ON

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        self.gateway.set_child_value(
            self.node_id, self.child_id, self.value_type, 1, ack=1
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        self.gateway.set_child_value(
            self.node_id, self.child_id, self.value_type, 0, ack=1
        )


DISCOVERY_SCHEMAS: list[MySensorsDiscoverySchema] = [
    MySensorsDiscoverySchema(
        platform=Platform.SWITCH,
        entity_class=MySensorsSwitch,
        child_types=frozenset(
            {
                Presentation.S_BINARY,
                Presentation.S_SPRINKLER,
                Presentation.S_WATER_QUALITY,
            }
        ),
        primary_value_types=(SetReq.V_STATUS,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SWITCH,
        entity_class=MySensorsSwitch,
        child_types=frozenset(
            {
                Presentation.S_DOOR,
                Presentation.S_MOISTURE,
                Presentation.S_MOTION,
                Presentation.S_SMOKE,
                Presentation.S_SOUND,
                Presentation.S_VIBRATION,
                Presentation.S_WATER_LEAK,
            }
        ),
        primary_value_types=(SetReq.V_ARMED,),
    ),
    MySensorsDiscoverySchema(
        platform=Platform.SWITCH,
        entity_class=MySensorsSwitch,
        child_types=frozenset({Presentation.S_LOCK}),
        primary_value_types=(SetReq.V_LOCK_STATUS,),
    ),
]
