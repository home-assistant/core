"""Event entities for the WeatherFlow integration."""

from dataclasses import dataclass
from typing import override

from pyweatherflowudp.device import EVENT_RAIN_START, EVENT_STRIKE, WeatherFlowDevice

from homeassistant.components.event import (
    DOMAIN as EVENT_DOMAIN,
    EventEntity,
    EventEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, LOGGER
from .coordinator import WeatherFlowConfigEntry
from .entity import WeatherFlowEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class WeatherFlowEventEntityDescription(EventEntityDescription):
    """Describes a WeatherFlow event entity."""

    wf_event: str
    device_attr: str
    event_types: list[str]


EVENT_DESCRIPTIONS: list[WeatherFlowEventEntityDescription] = [
    WeatherFlowEventEntityDescription(
        key="precip_start_event",
        translation_key="precip_start_event",
        event_types=["precipitation_start"],
        wf_event=EVENT_RAIN_START,
        device_attr="last_rain_start_event",
    ),
    WeatherFlowEventEntityDescription(
        key="lightning_strike_event",
        translation_key="lightning_strike_event",
        event_types=["lightning_strike"],
        wf_event=EVENT_STRIKE,
        device_attr="last_lightning_strike_event",
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WeatherFlowConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up WeatherFlow event entities using config entry."""

    coordinator = config_entry.runtime_data

    @callback
    def async_add_events(device: WeatherFlowDevice) -> None:
        LOGGER.debug("Adding events for %s", device)
        entity_registry = er.async_get(hass)
        entities: list[WeatherFlowEventEntity] = []
        for description in EVENT_DESCRIPTIONS:
            if hasattr(device, description.device_attr):
                entities.append(
                    WeatherFlowEventEntity(coordinator, device, description)
                )
            elif entity_id := entity_registry.async_get_entity_id(
                EVENT_DOMAIN, DOMAIN, f"{device.serial_number}_{description.key}"
            ):
                # The device never sends this event, so the entity could never fire.
                # Can be removed in HA Core 2027.5.
                entity_registry.async_remove(entity_id)
        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            coordinator.signal_device_add,
            async_add_events,
        )
    )


class WeatherFlowEventEntity(WeatherFlowEntity, EventEntity):
    """Generic WeatherFlow event entity."""

    entity_description: WeatherFlowEventEntityDescription

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the configured WeatherFlow device event."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.device.on(self.entity_description.wf_event, self._handle_event)
        )

    @callback
    def _handle_event(self, event) -> None:
        self._trigger_event(
            self.entity_description.event_types[0],
            {},
        )
        self.async_write_ha_state()
