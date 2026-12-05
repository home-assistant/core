"""Lock activity events for Schlage."""

from collections import Counter
from datetime import datetime
from typing import override

from pyschlage.log import LOG_ACTION_ACTION, UNKNOWN_ACTION, LockLog

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LockData, SchlageConfigEntry, SchlageDataUpdateCoordinator
from .entity import SchlageEntity

PARALLEL_UPDATES = 0

_MAX_SEEN_IDENTITIES = 1024

_ACTIVITY_TYPES: dict[int, tuple[str, str]] = {
    1: ("locked", "keypad"),
    2: ("unlocked", "keypad"),
    3: ("locked", "thumbturn"),
    4: ("unlocked", "thumbturn"),
    5: ("locked", "one_touch"),
    6: ("locked", "mobile_device"),
    7: ("unlocked", "mobile_device"),
    8: ("locked", "time"),
    9: ("unlocked", "time"),
    25: ("locked", "remote"),
    26: ("unlocked", "remote"),
    47: ("locked", "scheduled_locking"),
    52: ("unlocked", "apple_key"),
    53: ("locked", "apple_key"),
    59: ("locked", "uwb"),
    60: ("unlocked", "uwb"),
    68: ("unlocked", "inside_push_button"),
    69: ("locked", "inside_push_button"),
    70: ("unlocked", "inside_lever"),
    74: ("locked", "key_fob"),
    75: ("unlocked", "key_fob"),
    76: ("unlocked", "mechanical_key"),
    81: ("locked", "linked_lock"),
    82: ("unlocked", "linked_lock"),
}

type _LogIdentity = tuple[
    datetime, int, int, str | None, str | None, str | None, str | None
]


def _log_identity(log: LockLog) -> _LogIdentity:
    """Identify an entry using the fields exposed by pyschlage."""
    return (
        log.created_at,
        log.event_code,
        log.action,
        log.accessor_id,
        log.access_code_id,
        log.fob_id,
        log.linked_device_sn,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: SchlageConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Schlage activity events."""
    coordinator = config_entry.runtime_data

    @callback
    def _add_new_locks(locks: dict[str, LockData]) -> None:
        async_add_entities(
            SchlageActivityEvent(coordinator, device_id) for device_id in locks
        )

    _add_new_locks(coordinator.data)
    coordinator.new_locks_callbacks.append(_add_new_locks)


class SchlageActivityEvent(SchlageEntity, EventEntity):
    """Report individual lock and unlock activity from cloud history."""

    _attr_translation_key = "activity"
    _attr_event_types = ["locked", "unlocked"]

    def __init__(
        self, coordinator: SchlageDataUpdateCoordinator, device_id: str
    ) -> None:
        """Initialize the activity entity."""
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_activity"
        self._seen: Counter[_LogIdentity] = Counter()
        self._expired_through: datetime | None = None
        self._initialized = False

    @override
    async def async_added_to_hass(self) -> None:
        """Establish a baseline without emitting historical activity."""
        await super().async_added_to_hass()
        self._async_process_logs()

    @property
    @override
    def available(self) -> bool:
        """Cloud history remains useful when the physical lock is disconnected."""
        return (
            self.coordinator.last_update_success
            and self.device_id in self.coordinator.data
        )

    @callback
    def _async_process_logs(self) -> None:
        """Emit unseen entries in order, retaining identities for late arrivals."""
        if not self.available or not self._lock_data.logs_fetched:
            return

        counts: Counter[_LogIdentity] = Counter()
        for log in sorted(self._lock_data.logs, key=lambda log: log.created_at):
            if (
                self._expired_through is not None
                and log.created_at <= self._expired_through
            ):
                continue
            if (
                log.action not in (LOG_ACTION_ACTION, UNKNOWN_ACTION)
                or (activity := _ACTIVITY_TYPES.get(log.event_code)) is None
            ):
                continue
            identity = _log_identity(log)
            counts[identity] += 1
            if not self._initialized or counts[identity] <= self._seen[identity]:
                continue
            event_type, source = activity
            self._trigger_event(
                event_type,
                {"occurred_at": log.created_at.isoformat(), "source": source},
            )
            # Write each entry so automations observe every event in a batch.
            self.async_write_ha_state()

        # Keep maximum multiplicities because the API exposes no entry ID.
        self._seen |= counts
        if (excess := len(self._seen) - _MAX_SEEN_IDENTITIES) > 0:
            # Expire the entire boundary timestamp so entries at that time cannot replay.
            cutoff = sorted(identity[0] for identity in self._seen)[excess - 1]
            self._expired_through = cutoff
            self._seen = Counter(
                {
                    identity: count
                    for identity, count in self._seen.items()
                    if identity[0] > cutoff
                }
            )
        self._initialized = True

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Process activity when the cached history changes."""
        # The event trigger ignores transitions directly from unavailable.
        super()._handle_coordinator_update()
        self._async_process_logs()
