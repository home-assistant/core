"""Event entities for Harbor."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any, override

from harbor.events import (
    AudioClassificationUpdate,
    CameraEventUpdate,
    MotionDetectedUpdate,
    NoiseDetectedUpdate,
)

from homeassistant.components.event import (
    EventDeviceClass,
    EventEntity,
    EventEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HarborConfigEntry, HarborCoordinator
from .entity import HarborEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# The sounds the Harbor app lets the user choose for its AI sound alerts.
SOUND_CLASSIFICATIONS = ["cry", "cough", "laugh", "talk", "scream"]
ATTR_VOLUME_DECIBELS = "volume_decibels"


def _volume_attributes(
    event: NoiseDetectedUpdate | AudioClassificationUpdate,
) -> dict[str, Any]:
    """Return the measured level of a sound event."""
    return {ATTR_VOLUME_DECIBELS: event.volume_decibels}


@dataclass(frozen=True, kw_only=True)
class HarborEventEntityDescription[EventT: CameraEventUpdate](EventEntityDescription):
    """Describes a Harbor event entity."""

    event_class: type[EventT]
    event_type_fn: Callable[[EventT], str | None] | None = None
    """Return the event type to fire, or None for the only one in event_types."""
    attributes_fn: Callable[[EventT], dict[str, Any]] | None = None


EVENTS: tuple[HarborEventEntityDescription[Any], ...] = (
    HarborEventEntityDescription[MotionDetectedUpdate](
        key="motion",
        translation_key="motion",
        device_class=EventDeviceClass.MOTION,
        event_types=["motion"],
        event_class=MotionDetectedUpdate,
    ),
    HarborEventEntityDescription[NoiseDetectedUpdate](
        key="sound",
        translation_key="sound",
        event_types=["sound"],
        event_class=NoiseDetectedUpdate,
        attributes_fn=_volume_attributes,
    ),
    HarborEventEntityDescription[AudioClassificationUpdate](
        key="recognized_sound",
        translation_key="recognized_sound",
        event_types=SOUND_CLASSIFICATIONS,
        event_class=AudioClassificationUpdate,
        # The event's labels list the sounds the classifier listens for, not
        # what it heard, so only the classification names the sound.
        event_type_fn=lambda event: event.classification,
        attributes_fn=_volume_attributes,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Harbor event entities from a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(
        HarborEventEntity(coordinator, description) for description in EVENTS
    )


class HarborEventEntity(HarborEntity, EventEntity):
    """A Harbor detection, exposed as an event entity."""

    entity_description: HarborEventEntityDescription[Any]

    def __init__(
        self,
        coordinator: HarborCoordinator,
        description: HarborEventEntityDescription[Any],
    ) -> None:
        """Initialize the Harbor event entity."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the camera's detection events."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.device.subscribe(
                self.entity_description.event_class, self._async_handle_event
            )
        )

    @callback
    def _async_handle_event(self, event: CameraEventUpdate) -> None:
        """Trigger the entity when the camera reports a detection."""
        description = self.entity_description
        event_type = (
            description.event_type_fn(event)
            if description.event_type_fn
            else self.event_types[0]
        )
        if event_type not in self.event_types:
            _LOGGER.debug(
                "Ignoring unsupported event type for %s: %s", self.entity_id, event_type
            )
            return
        self._trigger_event(
            event_type,
            description.attributes_fn(event) if description.attributes_fn else None,
        )
        self.async_write_ha_state()
