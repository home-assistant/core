"""Timer lists for ESPHome voice satellites."""

from datetime import datetime
import logging
import math
from typing import TYPE_CHECKING, Any, override

from aioesphomeapi import APIConnectionError, VoiceAssistantTimerEventType

from homeassistant.components.timer_list import (
    LATE_FINISH,
    RestoreTimerListEntity,
    TimerItem,
    TimerListEvent,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import TIMER_LIST_KEY
from .entry_data import ESPHomeConfigEntry, RuntimeEntryData

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# The firmware has a single event for every change to a running timer.
_TIMER_EVENT_TYPES: dict[TimerListEventType, VoiceAssistantTimerEventType] = {
    TimerListEventType.CREATED: VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_STARTED,
    TimerListEventType.PAUSED: VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_UPDATED,
    TimerListEventType.UNPAUSED: (
        VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_UPDATED
    ),
    TimerListEventType.TIME_CHANGED: (
        VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_UPDATED
    ),
    TimerListEventType.CANCELLED: (
        VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_CANCELLED
    ),
    TimerListEventType.FINISHED: (
        VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_FINISHED
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ESPHomeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the timer list of an ESPHome voice satellite."""
    entry_data = entry.runtime_data
    device_info = entry_data.device_info
    if TYPE_CHECKING:
        assert device_info is not None
    async_add_entities([EsphomeTimerList(entry_data, device_info.mac_address)])


class EsphomeTimerList(RestoreTimerListEntity):
    """Timers of an ESPHome voice satellite, which the device shows and rings.

    Timers are kept in Home Assistant, so they keep running while the device is
    disconnected, and across restarts of Home Assistant. Once it listens again,
    it is sent every running timer, told to ring the ones that ran out in the
    meantime, if only a little while ago, and to drop the ones that were
    cancelled. It listens once the satellite has subscribed to its voice
    assistant: the firmware drops timer events from a connection that has not.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "timers"

    def __init__(self, entry_data: RuntimeEntryData, mac_address: str) -> None:
        """Initialize the timer list."""
        super().__init__()
        self._entry_data = entry_data
        # Running timers the device was told about, to cancel there when they
        # end while it is disconnected
        self._device_timers: dict[str, str | None] = {}
        self._attr_unique_id = f"{mac_address}-{TIMER_LIST_KEY}"
        self._attr_device_info = DeviceInfo(
            connections={(dr.CONNECTION_NETWORK_MAC, mac_address)}
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Send timer changes to the device."""
        await super().async_added_to_hass()
        self.async_on_remove(self.async_subscribe_updates(self._async_send_event))
        self.async_on_remove(
            self._entry_data.async_subscribe_voice_assistant_subscribed(
                self._async_sync_device
            )
        )
        if self._entry_data.voice_assistant_subscribed:
            self._async_sync_device()

    @override
    def _extra_stored_data(self) -> dict[str, Any]:
        """Store which timers the device was told about."""
        return {"device_timers": dict(self._device_timers)}

    @override
    def _restore_extra_data(self, data: dict[str, Any]) -> None:
        """Restore which timers the device was told about."""
        self._device_timers.update(data.get("device_timers", {}))

    @callback
    @override
    def _schedule_restored(self, hass: HomeAssistant) -> None:
        """Drop timers on the device that got too late to ring during startup."""
        super()._schedule_restored(hass)
        if self._entry_data.voice_assistant_subscribed:
            self._async_send_ended()

    @callback
    def _async_send_ended(self) -> None:
        """Tell the device to ring or drop the timers that ended without it."""
        now = dt_util.utcnow()
        timers = {timer.timer_id: timer for timer in self.timers}
        for timer_id, name in list(self._device_timers.items()):
            timer = timers.get(timer_id)
            if timer is not None and timer.status in (
                TimerStatus.ACTIVE,
                TimerStatus.PAUSED,
            ):
                continue
            if timer is not None and self._rings_late(timer, now):
                # Ran out while the device was away: it rings late, which the
                # firmware does only for a finished timer
                self._async_send(
                    VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_FINISHED,
                    timer_id,
                    name,
                    math.ceil(timer.total_duration.total_seconds()),
                    0,
                    False,
                )
                continue
            # Cancelled, removed, or ran out too long ago to ring now: dropped
            # there without a ring
            self._async_send(
                VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_CANCELLED,
                timer_id,
                name,
                0,
                0,
                False,
            )

    @callback
    def _async_sync_device(self) -> None:
        """Bring the device up to date with the timers."""
        self._async_send_ended()
        now = dt_util.utcnow()
        for item in self.timers:
            if item.status not in (TimerStatus.ACTIVE, TimerStatus.PAUSED):
                continue
            # The device may have missed changes or restarted and lost the
            # timer; an update adds a timer it does not know.
            self._async_send(
                VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_UPDATED,
                item.timer_id,
                item.name,
                math.ceil(item.total_duration.total_seconds()),
                math.ceil(item.remaining_at(now).total_seconds()),
                item.status == TimerStatus.ACTIVE,
            )
        self._evict_archived()

    def _rings_late(self, timer: TimerItem, now: datetime) -> bool:
        """Return if the device missed that a timer finished and should ring it."""
        return (
            timer.timer_id in self._device_timers
            and timer.status == TimerStatus.FINISHED
            and timer.ended_at is not None
            and now - timer.ended_at <= LATE_FINISH
        )

    @callback
    @override
    def _evict_archived(self) -> None:
        """Remove the oldest archived timers, unless the device has yet to ring one."""
        now = dt_util.utcnow()
        if not any(self._rings_late(timer, now) for timer in self.timers):
            super()._evict_archived()

    @callback
    def _async_send_event(self, event: TimerListEvent) -> None:
        """Send a timer change to the device."""
        if not self._entry_data.voice_assistant_subscribed:
            # Caught up with once it listens again
            return

        item = event.item
        if event.event_type == TimerListEventType.REMOVED:
            if item.status not in (TimerStatus.ACTIVE, TimerStatus.PAUSED):
                return
            # The device still has the timer, which it only drops when cancelled
            native_event_type = (
                VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_CANCELLED
            )
            seconds_left = 0
            is_active = False
        else:
            native_event_type = _TIMER_EVENT_TYPES[event.event_type]
            seconds_left = math.ceil(
                item.remaining_at(dt_util.utcnow()).total_seconds()
            )
            is_active = item.status == TimerStatus.ACTIVE

        self._async_send(
            native_event_type,
            item.timer_id,
            item.name,
            math.ceil(item.total_duration.total_seconds()),
            seconds_left,
            is_active,
        )

    @callback
    def _async_send(
        self,
        event_type: VoiceAssistantTimerEventType,
        timer_id: str,
        name: str | None,
        total_seconds: int,
        seconds_left: int,
        is_active: bool,
    ) -> None:
        """Send a timer event to the device and track what it shows."""
        try:
            self._entry_data.client.send_voice_assistant_timer_event(
                event_type, timer_id, name, total_seconds, seconds_left, is_active
            )
        except APIConnectionError as err:
            # The next reconnect brings the device up to date
            _LOGGER.debug("Could not send timer event for %s: %s", timer_id, err)
            return
        # Only once sent, so a timer is still cancelled on the next reconnect
        # if the connection drops while it is being cancelled
        if event_type in (
            VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_CANCELLED,
            VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_FINISHED,
        ):
            self._device_timers.pop(timer_id, None)
        else:
            self._device_timers[timer_id] = name
