"""Platform providing event entities for UniFi Protect."""

from abc import abstractmethod
from collections.abc import Callable, Iterable
import dataclasses
from typing import Any, override

from uiprotect import ProtectEvent
from uiprotect.data import (
    Bootstrap,
    EventType,
    Fob,
    LinkStation,
    ModelType,
    OnOffState,
    ProtectAdoptableDeviceModel,
    PublicCamera,
    PublicDeviceModel,
    SmartDetectObjectType,
)
from uiprotect.data.nvr import Event, EventDetectedThumbnail
from uiprotect.data.public_bootstrap import DEFAULT_PUBLIC_EVENT_CACHE_SIZE
from uiprotect.data.public_devices import PublicSensor, SensorFeatureCapability
from uiprotect.data.types import (
    AlarmHubInputStatus,
    AlarmHubTamperStatus,
    EventButtonType,
    SensorAlarmType,
)

from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
    EventEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_at

from .const import (
    ATTR_EVENT_ID,
    ATTR_EVENT_SOURCE,
    ATTR_SMART_DETECT_TYPES,
    EVENT_TYPE_FINGERPRINT_IDENTIFIED,
    EVENT_TYPE_FINGERPRINT_NOT_IDENTIFIED,
    EVENT_TYPE_NFC_SCANNED,
    EVENT_TYPE_PACKAGE_DETECTED,
    EVENT_TYPE_VEHICLE_DETECTED,
    KEYRINGS_KEY_TYPE_ID_NFC,
    KEYRINGS_ULP_ID,
    KEYRINGS_USER_FULL_NAME,
    KEYRINGS_USER_STATUS,
    VEHICLE_EVENT_DELAY_SECONDS,
)
from .data import ProtectData, ProtectDeviceType, UFPConfigEntry
from .entity import (
    EventEntityMixin,
    ProtectDeviceEntity,
    ProtectEventMixin,
    _async_capability_supported,
    async_remove_unsupported_sense_entities,
)

PARALLEL_UPDATES = 0

ATTR_INPUT = "input"
ATTR_STATUS = "status"

# Per-entity cap on tracked event ids for fire dedup. Not below the library's
# event cache: it ends stale events itself, and a forgotten one would fire again.
_MAX_TRACKED_EVENTS = DEFAULT_PUBLIC_EVENT_CACHE_SIZE


# Select best thumbnail
# Prefer thumbnails with LPR data, sorted by confidence
# LPR can be in: 1) group.matched_name (UFP 6.0+) or 2) name field
def _thumbnail_sort_key(t: EventDetectedThumbnail) -> tuple[bool, float, float]:
    """Sort key: (has_lpr, confidence, clock_best_wall)."""
    has_lpr = bool((t.group and t.group.matched_name) or (t.name and len(t.name) > 0))
    confidence = t.confidence or 0.0
    clock = t.clock_best_wall.timestamp() if t.clock_best_wall else 0.0
    return (has_lpr, confidence, clock)


def _add_ulp_user_infos(
    bootstrap: Bootstrap, event_data: dict[str, str], ulp_id: str
) -> None:
    """Add ULP user information to the event data."""
    if ulp_usr := bootstrap.ulp_users.by_ulp_id(ulp_id):
        event_data.update(
            {
                KEYRINGS_ULP_ID: ulp_usr.ulp_id,
                KEYRINGS_USER_FULL_NAME: ulp_usr.full_name,
                KEYRINGS_USER_STATUS: ulp_usr.status,
            }
        )


@dataclasses.dataclass(frozen=True, kw_only=True)
class ProtectEventEntityDescription(ProtectEventMixin, EventEntityDescription):
    """Describes UniFi Protect event entity."""

    entity_class: type[ProtectDeviceEntity]


# Protect emits overlapping ``smartDetectZone``, ``smartDetectLine``, and
# ``smartDetectLoiterZone`` frames for the same underlying detection, and a
# line-crossing or loitering detection can arrive as a standalone event of its
# own type — all three carry the same ``smartDetectTypes`` payload per the
# public API schema, so smart-detect entities subscribe to all of them.
_SMART_DETECT_EVENT_TYPES = (
    EventType.SMART_DETECT,
    EventType.SMART_DETECT_LINE,
    EventType.SMART_DETECT_LOITER,
)
# The event types uiprotect keeps in the camera's last smart detect event; a
# line crossing inside a zone can leave it on the line event.
_VEHICLE_EVENT_TYPES = (EventType.SMART_DETECT, EventType.SMART_DETECT_LINE)


@dataclasses.dataclass(frozen=True, kw_only=True)
class ProtectPublicEventEntityDescription(ProtectEventEntityDescription):
    """Describes an event entity fired from the public events WS."""

    ufp_public_event_types: tuple[EventType, ...]


@dataclasses.dataclass(frozen=True, kw_only=True)
class ProtectDetectionEventEntityDescription(ProtectPublicEventEntityDescription):
    """Describes a category detection event entity driven by the public events WS."""

    include_event_source: bool = False


class ProtectFireOnceMixin(EventEntity):
    """Dedup mixin for entities fired from the public events WS.

    A detection type can surface at the event start, on a later update, or only
    as the event ends, and every non-eviction change is dispatched, so firing is
    deduped per ``(event id, surfaced type, Protect event type)``.
    """

    # A device can run two overlapping events of the same category whose
    # dispatches interleave, so dedup tracks fired type pairs per recent event
    # id (bounded), not just the current one.
    _fired: dict[str, frozenset[tuple[str, EventType]]] | None = None

    @callback
    def _fire_once(
        self, event: ProtectEvent, event_type: str, event_data: dict[str, Any]
    ) -> None:
        """Fire once per event id, surfaced type, and Protect event type."""
        fired = self._fired
        if fired is None:
            fired = self._fired = {}
        # Pop-and-reinsert so any dispatch refreshes this event id's recency; a
        # long-running event that keeps updating is then not evicted below.
        types = fired.pop(event.id, frozenset())
        # Protect can reuse an event id across overlapping smart-detect sources,
        # so omitting event.type would swallow a later line or loiter event.
        fired_type = (event_type, event.type)
        if fired_type in types:
            fired[event.id] = types
            return
        fired[event.id] = types | {fired_type}
        if len(fired) > _MAX_TRACKED_EVENTS:
            del fired[next(iter(fired))]  # evict the least-recently-seen event id
        self._trigger_event(event_type, event_data)
        self.async_write_ha_state()


class ProtectPublicEventSubscriberEntity(ProtectDeviceEntity):
    """Base for entities fired from public events keyed by the device id.

    A re-adopted device gets a new id. In hybrid mode the private and public
    objects learn it independently, so both ids are subscribed while they differ.
    """

    _public_event_unsubs: list[CALLBACK_TYPE] | None = None
    _public_event_device_ids: frozenset[str] = frozenset()

    @abstractmethod
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        """Return the public event types and their callbacks."""

    @callback
    def _async_subscribe_public_events(self) -> None:
        device_ids = frozenset(
            obj.id for obj in (self.device, self._ufp_public_obj) if obj is not None
        )
        if device_ids == self._public_event_device_ids:
            return
        self._async_unsubscribe_public_events()
        self._public_event_device_ids = device_ids
        self._public_event_unsubs = [
            self.data.async_subscribe_public_event(
                device_id, event_type, update_callback
            )
            for device_id in device_ids
            for event_type, update_callback in self._async_public_event_subscriptions()
        ]

    @callback
    def _async_unsubscribe_public_events(self) -> None:
        for unsub in self._public_event_unsubs or ():
            unsub()
        self._public_event_unsubs = None
        self._public_event_device_ids = frozenset()

    @callback
    @override
    def _async_update_device_from_protect(self, device: ProtectDeviceType) -> None:
        super()._async_update_device_from_protect(device)
        if self._public_event_unsubs is not None:
            self._async_subscribe_public_events()

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the public events of this device."""
        await super().async_added_to_hass()
        self._async_subscribe_public_events()
        self.async_on_remove(self._async_unsubscribe_public_events)


class ProtectDevicePublicEventEntity(
    ProtectFireOnceMixin,
    EventEntityMixin,
    ProtectPublicEventSubscriberEntity,
    EventEntity,
):
    """Base for entities driven by the public events WS.

    Availability follows the public API (device present and connected) plus the
    events websocket, which is the only channel these entities fire from.
    """

    _ufp_uses_public = True
    _ufp_requires_events_ws = True

    entity_description: ProtectEventEntityDescription


class ProtectDeviceRingEventEntity(ProtectDevicePublicEventEntity):
    """A UniFi Protect doorbell ring event entity driven by the public events WS."""

    entity_description: ProtectEventEntityDescription

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        return ((EventType.RING, self._async_ring_event),)

    @callback
    def _async_ring_event(self, event: ProtectEvent) -> None:
        self._fire_once(event, DoorbellEventType.RING, {ATTR_EVENT_ID: event.id})


class ProtectDeviceNFCEventEntity(EventEntityMixin, ProtectDeviceEntity, EventEntity):
    """A UniFi Protect NFC event entity."""

    entity_description: ProtectEventEntityDescription

    @callback
    @override
    def _async_update_device_from_protect(self, device: ProtectDeviceType) -> None:
        description = self.entity_description

        prev_event = self._event
        prev_event_end = self._event_end
        super()._async_update_device_from_protect(device)
        if event := description.get_event_obj(device):
            self._event = event
            self._event_end = event.end

        if (
            event
            and not self._event_already_ended(prev_event, prev_event_end)
            and event.type is EventType.NFC_CARD_SCANNED
        ):
            event_data = {
                ATTR_EVENT_ID: event.id,
                KEYRINGS_USER_FULL_NAME: "",
                KEYRINGS_ULP_ID: "",
                KEYRINGS_USER_STATUS: "",
                KEYRINGS_KEY_TYPE_ID_NFC: "",
            }

            if event.metadata and event.metadata.nfc and event.metadata.nfc.nfc_id:
                nfc_id = event.metadata.nfc.nfc_id
                event_data[KEYRINGS_KEY_TYPE_ID_NFC] = nfc_id
                keyring = self.data.api.bootstrap.keyrings.by_registry_id(nfc_id)
                if keyring and keyring.ulp_user:
                    _add_ulp_user_infos(
                        self.data.api.bootstrap, event_data, keyring.ulp_user
                    )

            self._trigger_event(EVENT_TYPE_NFC_SCANNED, event_data)
            self.async_write_ha_state()


class ProtectDeviceFingerprintEventEntity(
    EventEntityMixin, ProtectDeviceEntity, EventEntity
):
    """A UniFi Protect fingerprint event entity."""

    entity_description: ProtectEventEntityDescription

    @callback
    @override
    def _async_update_device_from_protect(self, device: ProtectDeviceType) -> None:
        description = self.entity_description

        prev_event = self._event
        prev_event_end = self._event_end
        super()._async_update_device_from_protect(device)
        if event := description.get_event_obj(device):
            self._event = event
            self._event_end = event.end

        if (
            event
            and not self._event_already_ended(prev_event, prev_event_end)
            and event.type is EventType.FINGERPRINT_IDENTIFIED
        ):
            event_data = {
                ATTR_EVENT_ID: event.id,
                KEYRINGS_USER_FULL_NAME: "",
                KEYRINGS_ULP_ID: "",
            }
            event_identified = EVENT_TYPE_FINGERPRINT_NOT_IDENTIFIED
            if (
                event.metadata
                and event.metadata.fingerprint
                and event.metadata.fingerprint.ulp_id
            ):
                event_identified = EVENT_TYPE_FINGERPRINT_IDENTIFIED
                ulp_id = event.metadata.fingerprint.ulp_id
                if ulp_id:
                    event_data[KEYRINGS_ULP_ID] = ulp_id
                    _add_ulp_user_infos(self.data.api.bootstrap, event_data, ulp_id)

            self._trigger_event(event_identified, event_data)
            self.async_write_ha_state()


class ProtectDeviceVehicleEventEntity(
    EventEntityMixin, ProtectDeviceEntity, EventEntity
):
    """A UniFi Protect vehicle detection event entity.

    Vehicle detection events use a delayed firing mechanism to allow time for
    the best thumbnail (with license plate recognition data) to arrive. The
    timer is extended each time new thumbnails arrive for the same event. If
    a new event arrives while a timer is pending, the old event fires immediately
    with its stored thumbnails, then a new timer starts for the new event.
    """

    entity_description: ProtectEventEntityDescription
    _thumbnail_timer_cancel: CALLBACK_TYPE | None = None
    _latest_event_id: str | None = None
    _latest_thumbnails: list[EventDetectedThumbnail] | None = None
    _thumbnail_timer_due: float = 0.0  # Loop time when timer should fire
    _fired_event_id: str | None = None  # Track last fired event to prevent duplicates
    _fired_event_data: dict[str, Any] | None = None  # Track event data when fired

    @override
    async def async_added_to_hass(self) -> None:
        """Register cleanup callback when entity is added."""
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_thumbnail_timer)

    @callback
    def _cancel_thumbnail_timer(self) -> None:
        """Cancel pending thumbnail timer if one exists."""
        if self._thumbnail_timer_cancel:
            self._thumbnail_timer_cancel()
            self._thumbnail_timer_cancel = None

    @callback
    def _async_timer_callback(self, *_: Any) -> None:
        """Handle timer expiration - fire the vehicle event.

        If the due time was extended (new thumbnails arrived), re-arm the timer.
        Otherwise, fire the event with the stored thumbnails.
        """
        self._thumbnail_timer_cancel = None
        if self._thumbnail_timer_due > self.hass.loop.time():
            # Timer fired early because due time was extended; re-arm
            self._async_set_thumbnail_timer()
            return

        if self._latest_event_id:
            self._fire_vehicle_event(self._latest_event_id, self._latest_thumbnails)

    @staticmethod
    def _get_vehicle_thumbnails(event: Event) -> list[EventDetectedThumbnail]:
        """Get vehicle thumbnails from event."""
        if event.metadata and event.metadata.detected_thumbnails:
            return [
                t for t in event.metadata.detected_thumbnails if t.type == "vehicle"
            ]
        return []

    @staticmethod
    def _build_event_data(
        event_id: str, thumbnails: list[EventDetectedThumbnail]
    ) -> dict[str, Any]:
        """Build event data dictionary from thumbnails."""
        event_data: dict[str, Any] = {
            ATTR_EVENT_ID: event_id,
            "thumbnail_count": len(thumbnails),
        }

        thumbnail = max(thumbnails, key=_thumbnail_sort_key)

        # Add confidence if available
        if thumbnail.confidence is not None:
            event_data["confidence"] = thumbnail.confidence

        # Add best detection frame timestamp
        if thumbnail.clock_best_wall is not None:
            event_data["clock_best_wall"] = thumbnail.clock_best_wall.isoformat()

        # License plate from group.matched_name (UFP 6.0+) or name field (older)
        if thumbnail.group and thumbnail.group.matched_name:
            event_data["license_plate"] = thumbnail.group.matched_name
        elif thumbnail.name:
            event_data["license_plate"] = thumbnail.name

        # Add all thumbnail attributes as dict
        if thumbnail.attributes:
            event_data["attributes"] = thumbnail.attributes.unifi_dict()

        return event_data

    @callback
    def _fire_vehicle_event(
        self, event_id: str, thumbnails: list[EventDetectedThumbnail] | None = None
    ) -> None:
        """Fire the vehicle detection event with best available thumbnail.

        Args:
            event_id: The event ID to include in the fired event data.
            thumbnails: Pre-stored thumbnails to use. If None, fetches from
                the current event (used when event is still active).
        """
        if thumbnails is None:
            # No stored thumbnails; try to get from current event
            event = self.entity_description.get_event_obj(self.device)
            if not event or event.id != event_id:
                return
            thumbnails = self._get_vehicle_thumbnails(event)

        if not thumbnails:
            return

        event_data = self._build_event_data(event_id, thumbnails)

        # Prevent duplicate firing of same event with same data
        if self._fired_event_id == event_id and self._fired_event_data == event_data:
            return

        # Mark this event as fired with its data
        self._fired_event_id = event_id
        self._fired_event_data = event_data

        self._trigger_event(EVENT_TYPE_VEHICLE_DETECTED, event_data)
        self.async_write_ha_state()

    @callback
    def _async_set_thumbnail_timer(self) -> None:
        """Schedule the thumbnail timer to fire at _thumbnail_timer_due."""
        self._thumbnail_timer_cancel = async_call_at(
            self.hass,
            self._async_timer_callback,
            self._thumbnail_timer_due,
        )

    @callback
    @override
    def _async_update_device_from_protect(self, device: ProtectDeviceType) -> None:
        description = self.entity_description

        super()._async_update_device_from_protect(device)
        if event := description.get_event_obj(device):
            self._event = event
            self._event_end = event.end

        # Process vehicle detection events with thumbnails
        if (
            event
            and event.type in _VEHICLE_EVENT_TYPES
            and (thumbnails := self._get_vehicle_thumbnails(event))
        ):
            # Skip if same event with same data (no changes)
            if (
                self._fired_event_id == event.id
                and self._fired_event_data
                == self._build_event_data(event.id, thumbnails)
            ):
                return

            # New event arrived while timer pending for different event?
            # Fire the old event immediately since it has completed
            if self._latest_event_id and self._latest_event_id != event.id:
                # Only fire if we haven't already (shouldn't happen, but defensive)
                self._fire_vehicle_event(self._latest_event_id, self._latest_thumbnails)
                self._cancel_thumbnail_timer()

            # Store event data and extend/start the timer
            # Timer extension allows better thumbnails (with LPR) to arrive
            self._latest_event_id = event.id
            self._latest_thumbnails = thumbnails
            self._thumbnail_timer_due = (
                self.hass.loop.time() + VEHICLE_EVENT_DELAY_SECONDS
            )
            # Only schedule if no timer running; existing timer will re-arm
            if self._thumbnail_timer_cancel is None:
                self._async_set_thumbnail_timer()


class ProtectDeviceSmartDetectEventEntity(ProtectDevicePublicEventEntity):
    """A UniFi Protect smart-detect event entity driven by the public events WS.

    Used for object types that Protect models as discrete, point-in-time
    detections (e.g. package): the camera fires once with a cooldown and the
    smart-detect event is recorded already-ended, so a sustained binary sensor
    can never reflect it. The public events websocket delivers these as smart
    detection events (the private API only exposes the unhandled
    ``smartDetectObject`` model), so we subscribe there and fire a momentary
    event when the description's object type matches.
    """

    entity_description: ProtectEventEntityDescription

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        return (
            (event_type, self._async_smart_detect_event)
            for event_type in _SMART_DETECT_EVENT_TYPES
        )

    @callback
    def _async_smart_detect_event(self, event: ProtectEvent) -> None:
        description = self.entity_description
        event_types = description.event_types
        if event_types and description.ufp_obj_type in event.smart_detect_types:
            self._fire_once(
                event,
                event_types[0],
                {
                    ATTR_EVENT_ID: event.id,
                    ATTR_EVENT_SOURCE: event.type.value,
                },
            )


# Event types that differ from the library slug; unlisted types use the
# library slug so new ones still auto-surface.
_EVENT_TYPE_OVERRIDES = {
    SmartDetectObjectType.CMONX: "co",
    SmartDetectObjectType.SPEAK: "speaking",
    SmartDetectObjectType.BURGLAR: "car_alarm",
}


def _event_type(detected: SmartDetectObjectType) -> str:
    """Stable snake_case event type for a detection (HA translation-key rules)."""
    return _EVENT_TYPE_OVERRIDES.get(detected) or detected.slug


_SMART_OBJECT_EVENT_TYPES = [
    _event_type(t) for t in SmartDetectObjectType if t.audio_type is None
]
_SMART_AUDIO_EVENT_TYPES = [
    _event_type(t) for t in SmartDetectObjectType if t.audio_type is not None
]


class ProtectDeviceDetectionEventEntity(ProtectDevicePublicEventEntity):
    """A camera smart-detect category event entity (object or audio), public WS.

    Fires a momentary event for each detected type the entity surfaces. The
    ``event_types`` are derived from the uiprotect enum, so a new detection type
    is surfaced automatically without code changes (only a state label is added).
    The subscribed category comes from ``ufp_public_event_types``; the motion
    variant overrides the firing.
    """

    entity_description: ProtectDetectionEventEntityDescription

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        return (
            (event_type, self._async_detection_event)
            for event_type in self.entity_description.ufp_public_event_types
        )

    @callback
    def _async_detection_event(self, event: ProtectEvent) -> None:
        description = self.entity_description
        allowed = description.event_types or ()
        # One fire per detected type so each stays independently automatable
        # (incl. types with no binary sensor); carries the co-detected set known
        # at fire time (types can still arrive on a later update).
        detected = [_event_type(t) for t in event.smart_detect_types]
        for event_type in detected:
            if event_type in allowed:
                event_data: dict[str, Any] = {
                    ATTR_EVENT_ID: event.id,
                    ATTR_SMART_DETECT_TYPES: detected,
                }
                if description.include_event_source:
                    # Keep this raw: hassfest state translation keys reject
                    # camelCase, so normalization belongs in uiprotect. It remains
                    # recordable to distinguish overlapping sources in history.
                    event_data[ATTR_EVENT_SOURCE] = event.type.value
                self._fire_once(
                    event,
                    event_type,
                    event_data,
                )


class ProtectDeviceMotionEventEntity(ProtectDeviceDetectionEventEntity):
    """A camera motion-detection event entity (public events WS)."""

    @callback
    @override
    def _async_detection_event(self, event: ProtectEvent) -> None:
        self._fire_once(event, EventType.MOTION.value, {ATTR_EVENT_ID: event.id})


# Real hardware reports an empty ``feature_flags.buttons``, so the whole
# vocabulary is declared. Sourced from the enum matched against
# ``metadata.button`` below so the two cannot drift apart.
_FOB_EVENT_TYPES: list[str] = [
    button.name.lower()
    for button in EventButtonType
    if button is not EventButtonType.UNKNOWN
]


_FOB_EVENT_DESCRIPTION = EventEntityDescription(
    key="keyfob",
    translation_key="keyfob",
    event_types=_FOB_EVENT_TYPES,
)


class ProtectFobButtonEventEntity(
    ProtectFireOnceMixin, ProtectPublicEventSubscriberEntity, EventEntity
):
    """A UniFi Protect key fob button-press event entity.

    Each fob exposes one event entity that fires the pressed button (from a
    public ``sensorButtonPressed`` event's ``metadata.button``) as its event
    type.
    """

    _ufp_uses_public = True
    # Presses arrive only on the events websocket, so its health gates
    # availability on top of the devices websocket.
    _ufp_requires_events_ws = True

    def __init__(self, data: ProtectData, fob: Fob) -> None:
        """Initialize the key fob button event entity."""
        super().__init__(data, fob, _FOB_EVENT_DESCRIPTION)

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        # A press arrives as a ``sensorButtonPressed`` event whose ``device`` is
        # the fob and whose ``metadata.button`` is the pressed button.
        return ((EventType.SENSOR_BUTTON_PRESSED, self._async_button_event),)

    @callback
    def _async_button_event(self, event: ProtectEvent) -> None:
        if (metadata := event.metadata) is None or (button := metadata.button) is None:
            return
        # Skip a button added by newer firmware that coerces to
        # ``EventButtonType.UNKNOWN`` (not among the declared event types).
        if (button_type := button.name.lower()) not in self.event_types:
            return
        # A press is dispatched on every non-eviction change to its event, so
        # the same press can arrive more than once.
        self._fire_once(event, button_type, {ATTR_EVENT_ID: event.id})


_ALARM_HUB_INPUT_EVENT_TYPES: dict[EventType, str] = {
    EventType.ALARM_HUB_MOTION: "motion",
    EventType.ALARM_HUB_ENTRY_OPENED: "entry_opened",
    EventType.ALARM_HUB_ENTRY_CLOSED: "entry_closed",
    EventType.ALARM_HUB_SMOKE: "smoke",
    EventType.ALARM_HUB_GLASS_BREAK: "glass_break",
    EventType.ALARM_HUB_BUTTON_PRESS: "button_press",
    EventType.ALARM_HUB_TAMPER: "tamper",
}

_ALARM_HUB_EVENT_TYPES: dict[EventType, str] = {
    **_ALARM_HUB_INPUT_EVENT_TYPES,
    EventType.ALARM_HUB_DEVICE_TAMPER: "device_tamper",
    EventType.ALARM_HUB_RELAY_SWITCHED: "relay_switched",
    EventType.ALARM_HUB_BATTERY_LOW: "battery_low",
    EventType.ALARM_HUB_BATTERY_CONNECTED: "battery_connected",
}

_ALARM_HUB_EVENT_DESCRIPTION = EventEntityDescription(
    key="alarm_hub",
    translation_key="alarm_hub",
    event_types=list(_ALARM_HUB_EVENT_TYPES.values()),
)


def _alarm_hub_terminals(hub: LinkStation) -> set[int] | None:
    """Return the inputs that have a numbered terminal, if the hub lists them.

    The emergency input has its own connector and no number.
    """
    connector = (hub.alarm_hub or {}).get("connector")
    terminals = connector.get("tb") if isinstance(connector, dict) else None
    if not isinstance(terminals, dict):
        return None
    return {int(terminal) for terminal in terminals if terminal.isdecimal()}


# Statuses that report an input or the hub going back to rest. Only entry
# inputs have an event type of their own for that.
_ALARM_HUB_REST_STATUSES = frozenset(
    {AlarmHubInputStatus.NORMAL, AlarmHubTamperStatus.RESTORED}
)


def _alarm_hub_event_fires(event: ProtectEvent) -> bool:
    """Return whether an alarm hub event is fired.

    A return to rest is skipped, except the closing of an entry input.
    """
    if event.type is EventType.ALARM_HUB_ENTRY_CLOSED:
        return True
    metadata = event.metadata
    return metadata is None or metadata.status_text not in _ALARM_HUB_REST_STATUSES


def _alarm_hub_event_data(event: ProtectEvent) -> dict[str, Any]:
    """Return the event id and the reported status of an alarm hub event."""
    event_data: dict[str, Any] = {ATTR_EVENT_ID: event.id}
    if (metadata := event.metadata) is not None and metadata.status_text is not None:
        event_data[ATTR_STATUS] = metadata.status_text
    return event_data


def _alarm_hub_event_input(event: ProtectEvent) -> int | None:
    """Return the input an alarm hub event belongs to."""
    if (
        (metadata := event.metadata) is None
        or (pin := metadata.pin) is None
        or not pin.isdecimal()
    ):
        return None
    return int(pin)


class ProtectAlarmHubEventEntity(
    ProtectFireOnceMixin, ProtectPublicEventSubscriberEntity, EventEntity
):
    """The event entity of a UniFi Protect alarm hub itself.

    Fires the events of the hub and those of inputs without an entity of
    their own.
    """

    _attr_name = None  # device name is the entity name
    _unrecorded_attributes = frozenset({ATTR_EVENT_ID})
    _ufp_uses_public = True
    _ufp_requires_events_ws = True

    def __init__(
        self, data: ProtectData, hub: LinkStation, input_ids: frozenset[int]
    ) -> None:
        """Initialize the alarm hub event entity."""
        super().__init__(data, hub, _ALARM_HUB_EVENT_DESCRIPTION)
        self._input_ids = input_ids

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        return (
            (event_type, self._async_hub_event) for event_type in _ALARM_HUB_EVENT_TYPES
        )

    @callback
    def _async_hub_event(self, event: ProtectEvent) -> None:
        if not _alarm_hub_event_fires(event):
            return
        input_id = _alarm_hub_event_input(event)
        if event.type in _ALARM_HUB_INPUT_EVENT_TYPES and input_id in self._input_ids:
            # The entity of that input fires it.
            return
        event_data = _alarm_hub_event_data(event)
        hub = self._ufp_public_obj
        terminals = _alarm_hub_terminals(hub) if isinstance(hub, LinkStation) else None
        if input_id is not None and (terminals is None or input_id in terminals):
            # Protect numbers the inputs from 1, the API from 0.
            event_data[ATTR_INPUT] = input_id + 1
        self._fire_once(event, _ALARM_HUB_EVENT_TYPES[event.type], event_data)


class ProtectAlarmHubInputEventEntity(
    ProtectFireOnceMixin, ProtectPublicEventSubscriberEntity, EventEntity
):
    """The event entity of one input of a UniFi Protect alarm hub."""

    _unrecorded_attributes = frozenset({ATTR_EVENT_ID})
    _ufp_uses_public = True
    _ufp_requires_events_ws = True

    def __init__(
        self, data: ProtectData, hub: LinkStation, input_id: int, name: str | None
    ) -> None:
        """Initialize the alarm hub input event entity."""
        # The input type can change in Protect, so every type is declared.
        description = EventEntityDescription(
            key=f"input_{input_id}",
            translation_key="alarm_hub_input",
            event_types=list(_ALARM_HUB_INPUT_EVENT_TYPES.values()),
        )
        super().__init__(data, hub, description)
        self._input_id = input_id
        # Protect numbers the inputs from 1, the API from 0.
        self._attr_translation_placeholders = {"input": str(input_id + 1)}
        if name:
            # Device-provided names take precedence over the translated default.
            self._attr_name = name

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        return (
            (event_type, self._async_input_event)
            for event_type in _ALARM_HUB_INPUT_EVENT_TYPES
        )

    @callback
    def _async_input_event(self, event: ProtectEvent) -> None:
        if _alarm_hub_event_input(event) != self._input_id:
            return
        if not _alarm_hub_event_fires(event):
            return
        self._fire_once(
            event,
            _ALARM_HUB_INPUT_EVENT_TYPES[event.type],
            _alarm_hub_event_data(event),
        )


@callback
def _async_alarm_hub_event_entities(
    data: ProtectData, hub: LinkStation
) -> list[ProtectDeviceEntity]:
    """Build the event entities of one alarm hub.

    Every enabled input with a numbered terminal gets its own entity. A hub
    that lists no terminals gets one for every enabled input.
    """
    terminals = _alarm_hub_terminals(hub)
    inputs = {
        input_id: hub_input
        for input_id, hub_input in hub.alarm_hub_inputs.items()
        if hub_input.enable is OnOffState.ON
        and (terminals is None or input_id in terminals)
    }
    return [
        ProtectAlarmHubEventEntity(data, hub, frozenset(inputs)),
        *(
            ProtectAlarmHubInputEventEntity(data, hub, input_id, hub_input.name)
            for input_id, hub_input in inputs.items()
        ),
    ]


@dataclasses.dataclass(frozen=True, kw_only=True)
class ProtectSensorEventEntityDescription(ProtectPublicEventEntityDescription):
    """Describes a sensor event entity driven by the public events WS."""

    ufp_event_type_fn: Callable[[ProtectEvent], str | None]


class ProtectSensorEventEntity(ProtectDevicePublicEventEntity):
    """A sensor event entity that fires the mapped type of each public event."""

    entity_description: ProtectSensorEventEntityDescription

    @override
    def _async_public_event_subscriptions(
        self,
    ) -> Iterable[tuple[EventType, Callable[[ProtectEvent], None]]]:
        return (
            (event_type, self._async_sensor_event)
            for event_type in self.entity_description.ufp_public_event_types
        )

    @callback
    def _async_sensor_event(self, event: ProtectEvent) -> None:
        if (event_type := self.entity_description.ufp_event_type_fn(event)) is None:
            return
        self._fire_once(event, event_type, {ATTR_EVENT_ID: event.id})


_SENSOR_ALARM_EVENT_TYPES: dict[SensorAlarmType, str] = {
    SensorAlarmType.SMOKE: "smoke",
    SensorAlarmType.CO: "co",
}


def _sensor_alarm_event_type(event: ProtectEvent) -> str | None:
    """Event type of a ``sensorAlarm``; other alarm types are not surfaced."""
    if (alarm_type := event.alarm_type) is None:
        return None
    return _SENSOR_ALARM_EVENT_TYPES.get(alarm_type)


_MAINTENANCE_EVENT_TYPES: dict[EventType, str] = {
    EventType.SENSOR_SMOKE_TEST: "self_test",
    EventType.SENSOR_SMOKE_BATTERY_LOW: "battery_low",
    EventType.SENSOR_SMOKE_NEEDS_CLEANING: "needs_cleaning",
    EventType.SENSOR_SMOKE_FAULT: "smoke_fault",
    EventType.SENSOR_CO_FAULT: "co_fault",
    EventType.SENSOR_SMOKE_END_OF_LIFE: "end_of_life",
}


def _maintenance_event_type(event: ProtectEvent) -> str:
    """Event type of a smoke detector maintenance event."""
    return _MAINTENANCE_EVENT_TYPES[event.type]


SENSOR_EVENT_DESCRIPTIONS: tuple[ProtectSensorEventEntityDescription, ...] = (
    ProtectSensorEventEntityDescription(
        key="alarm",
        translation_key="alarm",
        event_types=list(_SENSOR_ALARM_EVENT_TYPES.values()),
        ufp_capability=SensorFeatureCapability.SMOKE,
        ufp_public_event_types=(EventType.SENSOR_ALARM,),
        ufp_event_type_fn=_sensor_alarm_event_type,
        entity_class=ProtectSensorEventEntity,
    ),
    ProtectSensorEventEntityDescription(
        key="maintenance",
        translation_key="maintenance",
        entity_category=EntityCategory.DIAGNOSTIC,
        event_types=list(_MAINTENANCE_EVENT_TYPES.values()),
        ufp_capability=SensorFeatureCapability.SMOKE,
        ufp_public_event_types=tuple(_MAINTENANCE_EVENT_TYPES),
        ufp_event_type_fn=_maintenance_event_type,
        entity_class=ProtectSensorEventEntity,
    ),
)

EVENT_DESCRIPTIONS: tuple[ProtectEventEntityDescription, ...] = (
    ProtectEventEntityDescription(
        key="doorbell",
        translation_key="doorbell",
        device_class=EventDeviceClass.DOORBELL,
        ufp_required_field="feature_flags.is_doorbell",
        event_types=[DoorbellEventType.RING],
        entity_class=ProtectDeviceRingEventEntity,
    ),
    ProtectEventEntityDescription(
        key="nfc",
        translation_key="nfc",
        ufp_required_field="feature_flags.support_nfc",
        ufp_event_obj="last_nfc_card_scanned_event",
        event_types=[EVENT_TYPE_NFC_SCANNED],
        entity_class=ProtectDeviceNFCEventEntity,
    ),
    ProtectEventEntityDescription(
        key="fingerprint",
        translation_key="fingerprint",
        ufp_required_field="feature_flags.has_fingerprint_sensor",
        ufp_event_obj="last_fingerprint_identified_event",
        event_types=[
            EVENT_TYPE_FINGERPRINT_IDENTIFIED,
            EVENT_TYPE_FINGERPRINT_NOT_IDENTIFIED,
        ],
        entity_class=ProtectDeviceFingerprintEventEntity,
    ),
    ProtectEventEntityDescription(
        key="vehicle",
        translation_key="vehicle",
        ufp_required_field="feature_flags.has_smart_detect",
        ufp_event_obj="last_smart_detect_event",
        event_types=[EVENT_TYPE_VEHICLE_DETECTED],
        entity_class=ProtectDeviceVehicleEventEntity,
    ),
    ProtectEventEntityDescription(
        key="package",
        translation_key="package",
        ufp_capability=SmartDetectObjectType.PACKAGE,
        ufp_obj_type=SmartDetectObjectType.PACKAGE,
        event_types=[EVENT_TYPE_PACKAGE_DETECTED],
        entity_class=ProtectDeviceSmartDetectEventEntity,
    ),
    ProtectDetectionEventEntityDescription(
        key="motion_detection",
        translation_key="motion_detection",
        device_class=EventDeviceClass.MOTION,
        event_types=[EventType.MOTION.value],
        ufp_public_event_types=(EventType.MOTION,),
        entity_class=ProtectDeviceMotionEventEntity,
    ),
    ProtectDetectionEventEntityDescription(
        key="smart_detection",
        translation_key="smart_detection",
        ufp_required_field="feature_flags.smart_detect_types",
        event_types=_SMART_OBJECT_EVENT_TYPES,
        ufp_public_event_types=_SMART_DETECT_EVENT_TYPES,
        include_event_source=True,
        entity_class=ProtectDeviceDetectionEventEntity,
    ),
    ProtectDetectionEventEntityDescription(
        key="sound_detection",
        translation_key="sound_detection",
        ufp_required_field="feature_flags.smart_detect_audio_types",
        event_types=_SMART_AUDIO_EVENT_TYPES,
        ufp_public_event_types=(EventType.SMART_AUDIO_DETECT,),
        entity_class=ProtectDeviceDetectionEventEntity,
    ),
)


@callback
def _async_event_entities(
    data: ProtectData,
    ufp_device: ProtectAdoptableDeviceModel | None = None,
) -> list[ProtectDeviceEntity]:
    return [
        description.entity_class(data, device, description)
        for device in (data.get_cameras() if ufp_device is None else [ufp_device])
        for description in EVENT_DESCRIPTIONS
        if description.has_required(device)
        and _async_capability_supported(None, device, description)
    ]


@callback
def _async_public_event_entities(
    data: ProtectData, camera: PublicCamera
) -> list[ProtectDeviceEntity]:
    # NFC, fingerprint and vehicle read their events from the private bootstrap;
    # the doorbell ring drops out on the missing public is_doorbell flag.
    return [
        description.entity_class(data, camera, description)
        for description in EVENT_DESCRIPTIONS
        if issubclass(description.entity_class, ProtectDevicePublicEventEntity)
        and description.has_required_public(camera)
        and _async_capability_supported(camera, None, description)
    ]


@callback
def _async_sensor_event_entities(
    data: ProtectData, device: ProtectDeviceType, public: PublicDeviceModel | None
) -> list[ProtectDeviceEntity]:
    # A sensor not yet mirrored publicly has no feature flags to check; it is
    # built and stays unavailable until its public object arrives.
    return [
        description.entity_class(data, device, description)
        for description in SENSOR_EVENT_DESCRIPTIONS
        if _async_capability_supported(public, None, description)
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UFPConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up event entities for UniFi Protect integration."""
    data = entry.runtime_data

    @callback
    def _add_new_public_device(device: PublicDeviceModel) -> None:
        if isinstance(device, Fob):
            async_add_entities([ProtectFobButtonEventEntity(data, device)])
        elif isinstance(device, LinkStation) and device.is_alarm_hub:
            async_add_entities(_async_alarm_hub_event_entities(data, device))
        elif isinstance(device, PublicCamera):
            async_add_entities(_async_public_event_entities(data, device))
        elif isinstance(device, PublicSensor):
            async_add_entities(_async_sensor_event_entities(data, device, device))

    entry.async_on_unload(
        async_dispatcher_connect(hass, data.public_add_signal, _add_new_public_device)
    )

    async_remove_unsupported_sense_entities(
        hass, Platform.EVENT, data, SENSOR_EVENT_DESCRIPTIONS
    )

    # The public bootstrap is primed only with an API key and supported NVR
    # firmware; without it there are no fobs or alarm hubs to expose.
    api = data.api
    if api.has_public_bootstrap:
        async_add_entities(
            [
                *(
                    ProtectFobButtonEventEntity(data, fob)
                    for fob in api.public_bootstrap.fobs.values()
                ),
                *(
                    entity
                    for hub in api.public_bootstrap.alarm_hubs.values()
                    for entity in _async_alarm_hub_event_entities(data, hub)
                ),
            ]
        )

    if api.is_public_only:
        public_entities = [
            entity
            for public, _ in data.get_public_cameras()
            if public is not None
            for entity in _async_public_event_entities(data, public)
        ]
        public_entities.extend(
            entity
            for public, _ in data.get_public_devices(ModelType.SENSOR)
            if public is not None
            for entity in _async_sensor_event_entities(data, public, public)
        )
        async_add_entities(public_entities)
        return

    # Everything below is driven by the private bootstrap, which public-only
    # entries do not have.

    @callback
    def _add_new_device(device: ProtectAdoptableDeviceModel) -> None:
        # AiPort inherits from Camera but should not create camera-specific entities
        if device.is_adopted and device.model is ModelType.CAMERA:
            async_add_entities(_async_event_entities(data, ufp_device=device))
        elif device.model is ModelType.SENSOR:
            async_add_entities(
                _async_sensor_event_entities(
                    data, device, data.async_get_public_device(device)
                )
            )

    data.async_subscribe_adopt(_add_new_device)
    entities = _async_event_entities(data)
    entities.extend(
        entity
        for public, private in data.get_public_devices(ModelType.SENSOR)
        if private is not None
        for entity in _async_sensor_event_entities(data, private, public)
    )
    async_add_entities(entities)
