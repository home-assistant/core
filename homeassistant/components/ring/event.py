"""Component providing support for ring events."""

from dataclasses import dataclass
from typing import Generic, override

from ring_doorbell import RingCapability, RingEvent as RingAlert
from ring_doorbell.const import KIND_DING, KIND_INTERCOM_UNLOCK, KIND_MOTION
from ring_doorbell.event import RingEventKey

from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
    EventEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RingConfigEntry, RingListenCoordinator
from .entity import RingBaseEntity, RingDeviceT

# Event entity does not perform updates or actions.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class RingEventEntityDescription(EventEntityDescription, Generic[RingDeviceT]):  # noqa: UP046
    """Base class for event entity description."""

    capability: RingCapability


EVENT_DESCRIPTIONS: tuple[RingEventEntityDescription, ...] = (
    RingEventEntityDescription(
        key=KIND_DING,
        translation_key=KIND_DING,
        device_class=EventDeviceClass.DOORBELL,
        event_types=[DoorbellEventType.RING],
        capability=RingCapability.DING,
    ),
    RingEventEntityDescription(
        key=KIND_MOTION,
        translation_key=KIND_MOTION,
        device_class=EventDeviceClass.MOTION,
        event_types=[KIND_MOTION],
        capability=RingCapability.MOTION_DETECTION,
    ),
    RingEventEntityDescription(
        key=KIND_INTERCOM_UNLOCK,
        translation_key=KIND_INTERCOM_UNLOCK,
        device_class=EventDeviceClass.BUTTON,
        event_types=[KIND_INTERCOM_UNLOCK],
        capability=RingCapability.OPEN,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RingConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up events for a Ring device."""
    ring_data = entry.runtime_data
    listen_coordinator = ring_data.listen_coordinator

    async_add_entities(
        RingEvent(device, listen_coordinator, description)
        for description in EVENT_DESCRIPTIONS
        for device in ring_data.devices.all_devices
        if device.has_capability(description.capability)
    )


class RingEvent(RingBaseEntity[RingListenCoordinator, RingDeviceT], EventEntity):
    """An event implementation for Ring device."""

    entity_description: RingEventEntityDescription[RingDeviceT]

    def __init__(
        self,
        device: RingDeviceT,
        coordinator: RingListenCoordinator,
        description: RingEventEntityDescription[RingDeviceT],
    ) -> None:
        """Initialize a event entity for Ring device."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._event_key: RingEventKey | None = None
        self._event_details: dict[str, str] = {}
        self._attr_unique_id = f"{device.id}-{description.key}"

    def _get_coordinator_alert(self) -> RingAlert | None:
        return self.coordinator.alerts.get(
            (self._device.device_api_id, self.entity_description.key)
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        if alert := self._get_coordinator_alert():
            key = alert.get_key()
            if key == self._event_key:
                self._event_details.update(self._details(alert))
            elif not alert.is_update:
                self._event_key = key
                self._event_details = self._details(alert)
                self._trigger_event(
                    DoorbellEventType.RING if alert.kind == KIND_DING else alert.kind,
                    self._event_details,
                )
        super()._handle_coordinator_update()

    @staticmethod
    def _details(alert: RingAlert) -> dict[str, str]:
        return {
            name: value
            for name, value in (
                ("detection_type", alert.detection_type),
                ("description", alert.description),
                ("description_provider", alert.description_provider),
            )
            if value is not None
        }

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return self.coordinator.event_listener.connected

    @override
    async def async_update(self) -> None:
        """All updates are passive."""
