"""Support for Alexa Devices timers."""

from datetime import timedelta
from typing import override

from aioamazondevices.const.schedules import TIMER_STATUS_RUNNING
from aioamazondevices.structures import AmazonTimer

from homeassistant.components.timer_list import (
    TimerItem,
    TimerListEntity,
    TimerListEntityFeature,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import AmazonConfigEntry, AmazonDevicesCoordinator
from .entity import AmazonEntity

# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


def _as_timer_item(timer: AmazonTimer) -> TimerItem:
    """Convert a library timer into a timer list item."""
    if timer.status == TIMER_STATUS_RUNNING:
        status = TimerStatus.ACTIVE
        finishes_at = dt_util.as_utc(timer.finishes_at) if timer.finishes_at else None
        paused_remaining = None
    else:
        status = TimerStatus.PAUSED
        finishes_at = None
        paused_remaining = (
            timedelta(seconds=timer.remaining_duration)
            if timer.remaining_duration is not None
            else None
        )

    return TimerItem(
        timer_id=timer.id,
        name=timer.label,
        status=status,
        created_duration=timedelta(seconds=timer.original_duration),
        created_at=dt_util.as_utc(timer.created_at),
        finishes_at=finishes_at,
        paused_remaining=paused_remaining,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmazonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Alexa Devices timers based on a config entry."""
    coordinator = entry.runtime_data

    known_devices: set[str] = set()

    def _check_device() -> None:
        current_devices = set(coordinator.data)
        known_devices.intersection_update(current_devices)
        new_devices = current_devices - known_devices
        if new_devices:
            known_devices.update(new_devices)
            async_add_entities(
                AlexaTimerList(coordinator, serial_num)
                for serial_num in new_devices
                if coordinator.data[serial_num].notifications_supported
            )

    _check_device()
    entry.async_on_unload(coordinator.async_add_listener(_check_device))


class AlexaTimerList(AmazonEntity, TimerListEntity):
    """Running and paused timers of an Alexa device.

    Amazon owns the timers and pushes the full set of running and paused ones;
    this entity mirrors them read-only. Finished and cancelled timers are
    dropped by Amazon, so they are reported as removed rather than archived.
    """

    _attr_supported_features = TimerListEntityFeature(0)

    def __init__(self, coordinator: AmazonDevicesCoordinator, serial_num: str) -> None:
        """Initialize the timer list entity."""
        AmazonEntity.__init__(
            self,
            coordinator,
            serial_num,
            EntityDescription(key="timers", translation_key="timers"),
        )
        TimerListEntity.__init__(self)
        self._timers: dict[str, TimerItem] = {
            item.timer_id: item for item in self._current_items()
        }

    def _current_items(self) -> list[TimerItem]:
        """Return the device's timers as timer list items."""
        return [
            _as_timer_item(timer)
            for timer in self.coordinator.timers.get(self._serial_num, [])
        ]

    @property
    @override
    def timers(self) -> list[TimerItem]:
        """Return the timers in the list."""
        return list(self._timers.values())

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Reconcile the local timers with the pushed state, emitting events."""
        current = {item.timer_id: item for item in self._current_items()}

        for timer_id in self._timers.keys() - current.keys():
            self._notify(TimerListEventType.REMOVED, self._timers.pop(timer_id))

        for timer_id, item in current.items():
            if (previous := self._timers.get(timer_id)) is None:
                self._timers[timer_id] = item
                self._notify(TimerListEventType.CREATED, item)
            elif previous.status != item.status:
                self._timers[timer_id] = item
                event_type = (
                    TimerListEventType.UNPAUSED
                    if item.status == TimerStatus.ACTIVE
                    else TimerListEventType.PAUSED
                )
                self._notify(event_type, item)
            elif (delta := self._time_delta(previous, item)) is not None:
                self._timers[timer_id] = item
                self._notify(TimerListEventType.TIME_CHANGED, item, delta=delta)

        # Written unconditionally so an availability change is reflected even
        # when no timer changed
        self.async_write_ha_state()

    @callback
    def _time_delta(self, previous: TimerItem, current: TimerItem) -> timedelta | None:
        """Return how much time was added since the previous state, if any."""
        now = dt_util.utcnow()
        delta = current.remaining_at(now) - previous.remaining_at(now)
        return delta or None
