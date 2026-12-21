"""Support for Alexa Devices timers."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial
from typing import override

from aioamazondevices.const.schedules import TIMER_STATUS_RUNNING
from aioamazondevices.structures import AmazonTimer

from homeassistant.components.timer_list import (
    DOMAIN as TIMER_LIST_DOMAIN,
    TimerItem,
    TimerListEntity,
    TimerListEntityFeature,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import AmazonConfigEntry, AmazonDevicesCoordinator, alexa_api_call
from .entity import AmazonEntity

# Serialize action service calls: the device re-arms a timer from its cached
# remaining, so overlapping changes to one timer would lose an update and race
# the pending delta; reads come from the coordinator and are unaffected. Voice
# intents bypass this semaphore, so mutations also take a per-entity lock.
PARALLEL_UPDATES = 1


def _as_timer_item(timer: AmazonTimer, now: datetime) -> TimerItem:
    """Convert a library timer into a timer list item."""
    created_duration = timedelta(seconds=timer.original_duration)
    if timer.status == TIMER_STATUS_RUNNING:
        status = TimerStatus.ACTIVE
        finishes_at = dt_util.as_utc(timer.finishes_at) if timer.finishes_at else None
        paused_remaining = None
        remaining = (
            max(timedelta(0), finishes_at - now) if finishes_at else timedelta(0)
        )
    else:
        status = TimerStatus.PAUSED
        finishes_at = None
        paused_remaining = (
            timedelta(seconds=timer.remaining_duration)
            if timer.remaining_duration is not None
            else None
        )
        remaining = paused_remaining or timedelta(0)

    return TimerItem(
        timer_id=timer.id,
        name=timer.label,
        status=status,
        created_duration=created_duration,
        created_at=dt_util.as_utc(timer.created_at),
        # A timer extended past its original duration needs a bigger total so
        # progress never exceeds it
        total_duration=max(created_duration, remaining),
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
    """Running, paused and ringing timers of an Alexa device.

    Amazon owns the timers and pushes the full set of them; this entity mirrors
    them and forwards changes back through the library. A timer that reaches its
    deadline keeps being pushed as running while it rings, so it is reported
    finished once the deadline passes and removed when it is later dismissed or
    otherwise disappears. Cancelling deletes the timer on the device. Amazon has
    no create or finish-on-demand endpoint, so those features are not advertised.
    """

    _attr_supported_features = (
        TimerListEntityFeature.PAUSE_TIMER
        | TimerListEntityFeature.ADD_TIME
        | TimerListEntityFeature.CANCEL_TIMER
    )

    def __init__(self, coordinator: AmazonDevicesCoordinator, serial_num: str) -> None:
        """Initialize the timer list entity."""
        AmazonEntity.__init__(
            self,
            coordinator,
            serial_num,
            EntityDescription(key="timers", translation_key="timers"),
        )
        TimerListEntity.__init__(self)
        # Serializes the action methods: voice intents call them directly,
        # bypassing the PARALLEL_UPDATES service semaphore, so two calls could
        # otherwise interleave across their remote awaits.
        self._action_lock = asyncio.Lock()
        self._pending_add_time: dict[str, timedelta] = {}
        self._pending_cancel: set[str] = set()
        self._cancelled: set[str] = set()
        self._finished: set[str] = set()
        # Normalize the initial snapshot the same way a push is reconciled so a
        # timer already ringing at startup is reported finished, not active.
        now = dt_util.utcnow()
        self._timers: dict[str, TimerItem] = {}
        for item in self._current_items(now):
            if self._mark_finished_if_elapsed(item, now, None):
                self._finished.add(item.timer_id)
            self._timers[item.timer_id] = item

    def _current_items(self, now: datetime) -> list[TimerItem]:
        """Return the device's timers as timer list items."""
        return [
            _as_timer_item(timer, now)
            for timer in self.coordinator.timers.get(self._serial_num, [])
        ]

    @staticmethod
    def _mark_finished_if_elapsed(
        item: TimerItem, now: datetime, previous_ended_at: datetime | None
    ) -> bool:
        """Mark a timer finished when it is pushed as running past its deadline.

        Amazon keeps pushing a fired timer as running while it rings, so an
        elapsed deadline is how a finish is observed. Returns whether the item
        is finished afterwards.
        """
        if (
            item.status == TimerStatus.ACTIVE
            and item.finishes_at is not None
            and item.finishes_at <= now
        ):
            item.status = TimerStatus.FINISHED
            item.finishes_at = None
            item.ended_at = previous_ended_at if previous_ended_at is not None else now
        return item.status == TimerStatus.FINISHED

    @property
    @override
    def timers(self) -> list[TimerItem]:
        """Return the timers in the list."""
        return list(self._timers.values())

    def _get_timer(self, timer_id: str) -> TimerItem:
        """Return a mirrored timer by id or raise if it is unknown."""
        if (timer := self._timers.get(timer_id)) is None:
            raise ServiceValidationError(
                translation_domain=TIMER_LIST_DOMAIN,
                translation_key="timer_not_found",
                translation_placeholders={"timer_id": timer_id},
            )
        return timer

    async def _send_command_and_sync(self, func: Callable[[], Awaitable[None]]) -> None:
        """Send a timer command, then sync the updated state back from Amazon.

        The library commands only send the request and return no state, so the
        mirror is refreshed with an explicit notifications sync; the reconcile
        on that sync emits the change event. Timers share the notification
        endpoint, so the sync goes through it.

        The sync fetches Amazon's authoritative state (e.g. the recomputed
        deadline), so the action emits its event synchronously with the exact
        result rather than waiting on the push. Amazon still sends a
        NotificationChange push for the change shortly after, which the library
        debounces into one more fetch; that arrives identical to what this sync
        already stored, so its reconcile is a no-op.
        """
        async with alexa_api_call(self.coordinator):
            await func()
            await self.coordinator.api.sync_notifications()

    @override
    async def async_pause_timer(self, timer_id: str) -> None:
        """Pause a running timer."""
        async with self._action_lock:
            if self._get_timer(timer_id).status != TimerStatus.ACTIVE:
                return
            await self._send_command_and_sync(
                partial(self.coordinator.api.pause_timer, timer_id)
            )

    @override
    async def async_unpause_timer(self, timer_id: str) -> None:
        """Resume a paused timer."""
        async with self._action_lock:
            if self._get_timer(timer_id).status != TimerStatus.PAUSED:
                return
            await self._send_command_and_sync(
                partial(self.coordinator.api.resume_timer, timer_id)
            )

    @override
    async def async_add_time(self, timer_id: str, duration: timedelta) -> None:
        """Add (or, with a negative duration, subtract) time on a timer.

        Amazon re-arms the timer to apply the change, so adding time to a paused
        timer resumes it. The reconcile reports that as unpaused and cannot
        derive the delta across the pause, so the requested signed delta is
        carried in and emitted as the time change the action contract promises.
        """
        if not duration:
            return
        async with self._action_lock:
            if self._get_timer(timer_id).status not in (
                TimerStatus.ACTIVE,
                TimerStatus.PAUSED,
            ):
                return
            self._pending_add_time[timer_id] = duration
            try:
                await self._send_command_and_sync(
                    partial(self.coordinator.api.change_timer, timer_id, duration)
                )
            finally:
                # The reconcile on the refresh consumes it; drop a leftover (an
                # unchanged or clamped result) so it cannot attach to a later
                # change.
                self._pending_add_time.pop(timer_id, None)

    @override
    async def async_cancel_timer(self, timer_id: str) -> None:
        """Cancel a timer, deleting it from the device.

        Amazon drops the timer instead of keeping it as cancelled, so the
        cancellation is emitted here rather than waiting for the reconcile,
        which would otherwise only see it disappear and report it as removed.
        """
        async with self._action_lock:
            if timer_id in self._cancelled:
                # Already cancelled and not yet dropped by the device sync; the
                # contract wants a repeat cancel to do nothing rather than raise.
                return
            timer = self._get_timer(timer_id)
            if timer.status not in (TimerStatus.ACTIVE, TimerStatus.PAUSED):
                return
            # A confirmation push can drop the timer before delete_timer
            # returns; hold the id so the reconcile defers its removal and this
            # cancel wins.
            self._pending_cancel.add(timer_id)
            try:
                async with alexa_api_call(self.coordinator):
                    await self.coordinator.api.delete_timer(timer_id)
            finally:
                self._pending_cancel.discard(timer_id)
            cancelled = self._timers.pop(timer_id)
            # The coordinator cache still lists it until the next timer sync;
            # hold the id so an unrelated push cannot resurrect it as a new
            # timer.
            self._cancelled.add(timer_id)
            cancelled.status = TimerStatus.CANCELLED
            cancelled.finishes_at = None
            cancelled.paused_remaining = None
            cancelled.ended_at = dt_util.utcnow()
            self._notify(TimerListEventType.CANCELLED, cancelled)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Reconcile the local timers with the pushed state, emitting events."""
        now = dt_util.utcnow()
        current = {item.timer_id: item for item in self._current_items(now)}

        # A just-cancelled timer lingers in the coordinator cache until the next
        # timer sync. Drop it from this snapshot so an unrelated push cannot
        # re-add it, and forget the id once the cache has caught up.
        if self._cancelled:
            self._cancelled &= current.keys()
            current = {
                timer_id: item
                for timer_id, item in current.items()
                if timer_id not in self._cancelled
            }

        for timer_id in self._timers.keys() - current.keys():
            if timer_id in self._pending_cancel:
                # A cancel is in flight for this id; let it emit CANCELLED
                # rather than racing it with a REMOVED here.
                continue
            self._finished.discard(timer_id)
            self._notify(TimerListEventType.REMOVED, self._timers.pop(timer_id))

        for timer_id, item in current.items():
            previous = self._timers.get(timer_id)

            self._mark_finished_if_elapsed(
                item, now, previous.ended_at if previous is not None else None
            )

            if previous is not None:
                # The progress total only ever grows
                item.total_duration = max(item.total_duration, previous.total_duration)
            # Always store the latest item so changes without an event, such as
            # a renamed timer, are not left stale
            self._timers[timer_id] = item

            if item.status == TimerStatus.FINISHED:
                # Emit once; later snapshots keep pushing it as running until
                # it is dismissed.
                if timer_id not in self._finished:
                    self._finished.add(timer_id)
                    self._notify(TimerListEventType.FINISHED, item)
                continue

            # A re-armed timer (same id, future deadline again) is active once
            # more, so forget the marker or its next finish would be suppressed.
            self._finished.discard(timer_id)

            if previous is None:
                self._notify(TimerListEventType.CREATED, item)
                continue

            status_changed = previous.status != item.status
            if status_changed:
                event_type = (
                    TimerListEventType.UNPAUSED
                    if item.status == TimerStatus.ACTIVE
                    else TimerListEventType.PAUSED
                )
                self._notify(event_type, item)

            # An add_time of ours reports the exact requested delta, even when it
            # crossed a pause boundary above; a change seen from elsewhere falls
            # back to the delta observed between snapshots.
            observed = None if status_changed else self._time_delta(previous, item)
            if status_changed or observed is not None:
                pending = self._pending_add_time.pop(timer_id, None)
                delta = pending if pending is not None else observed
                if delta is not None:
                    self._notify(TimerListEventType.TIME_CHANGED, item, delta=delta)

        # Written unconditionally so an availability change is reflected even
        # when no timer changed
        self.async_write_ha_state()

    @callback
    def _time_delta(self, previous: TimerItem, current: TimerItem) -> timedelta | None:
        """Return how much time was added since the previous state, if any.

        Compared on the raw deadline or paused remaining, never on the live
        remaining, which clamps at zero and would hide a change past the old
        deadline. The caller only reaches here with an unchanged status.
        """
        if current.status == TimerStatus.ACTIVE:
            if previous.finishes_at is None or current.finishes_at is None:
                return None
            delta = current.finishes_at - previous.finishes_at
        else:
            if previous.paused_remaining is None or current.paused_remaining is None:
                return None
            delta = current.paused_remaining - previous.paused_remaining
        return delta or None
