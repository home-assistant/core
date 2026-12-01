"""Local remaining-time clock for the plug countdown number."""

from collections.abc import Callable
from datetime import datetime, timedelta
from math import ceil
from time import monotonic
from typing import TYPE_CHECKING

from pyimouapi.const import PARAM_STATE
from pyimouapi.ha_device import ImouHaDevice

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import PARAM_COUNT_DOWN_SWITCH, imou_device_identifier

if TYPE_CHECKING:
    from .coordinator import ImouDataUpdateCoordinator

_TICK = timedelta(minutes=1)
# Brief guard so a poll that returns right after a write cannot jump the UI
# before the cloud has the new value. Longer in-flight polls use write revisions.
_WRITE_GUARD_SECONDS = 15


def parse_countdown_minutes(device: ImouHaDevice) -> int:
    """Return the device's countdown minutes, or 0 when missing or invalid."""
    raw = device.texts.get(PARAM_COUNT_DOWN_SWITCH, {}).get(PARAM_STATE, "0")
    try:
        return max(0, int(raw))
    except TypeError, ValueError:
        return 0


class CountdownTracker:
    """Count remaining minutes locally so the number still moves without a poll."""

    def __init__(self) -> None:
        """Initialize empty tracking state."""
        self._ends: dict[str, datetime] = {}
        self._local_expired: set[str] = set()
        self._write_rev: dict[str, int] = {}
        self._written_at: dict[str, float] = {}
        self._expire_unsub: dict[str, Callable[[], None]] = {}
        self._tick_unsub: Callable[[], None] | None = None

    def write_revisions(self) -> dict[str, int]:
        """Return a snapshot of write revisions for in-flight poll guards."""
        return dict(self._write_rev)

    def tracks(self, device_key: str) -> bool:
        """Return True when the local clock, not the device cache, owns the value."""
        return device_key in self._ends or device_key in self._local_expired

    def remaining_minutes(self, device_key: str) -> int:
        """Return whole minutes left, rounding up so 1s still shows as 1."""
        if device_key in self._local_expired and device_key not in self._ends:
            return 0
        end = self._ends.get(device_key)
        if end is None:
            return 0
        secs = (end - dt_util.utcnow()).total_seconds()
        if secs <= 0:
            return 0
        return ceil(secs / 60)

    def start_minutes(
        self,
        hass: HomeAssistant,
        coordinator: ImouDataUpdateCoordinator,
        device_key: str,
        minutes: int,
    ) -> None:
        """Start, replace, or cancel the local clock for one device."""
        self._cancel_expire(device_key)
        self._write_rev[device_key] = self._write_rev.get(device_key, 0) + 1
        self._written_at[device_key] = monotonic()
        if minutes <= 0:
            self._ends.pop(device_key, None)
            self._local_expired.add(device_key)
            self._maybe_stop_tick()
            return
        self._local_expired.discard(device_key)
        self._arm(
            hass,
            coordinator,
            device_key,
            dt_util.utcnow() + timedelta(minutes=minutes),
        )

    def seed_if_idle(
        self,
        hass: HomeAssistant,
        coordinator: ImouDataUpdateCoordinator,
        device: ImouHaDevice,
    ) -> None:
        """Start from the device value when Home Assistant has no local clock yet."""
        device_key = imou_device_identifier(device)
        if device_key in self._ends:
            return
        minutes = parse_countdown_minutes(device)
        if minutes:
            self.start_minutes(hass, coordinator, device_key, minutes)

    def sync_from_device(
        self,
        hass: HomeAssistant,
        coordinator: ImouDataUpdateCoordinator,
        device: ImouHaDevice,
    ) -> None:
        """Align the local clock when the cloud disagrees meaningfully.

        Cloud values are whole minutes. Tolerate a one-minute gap only while
        both sides agree on active vs inactive, so a start or cancel outside
        Home Assistant is not ignored.
        """
        device_key = imou_device_identifier(device)
        written = self._written_at.get(device_key)
        if written is not None and monotonic() - written < _WRITE_GUARD_SECONDS:
            return
        cloud = parse_countdown_minutes(device)
        if self.tracks(device_key):
            local = self.remaining_minutes(device_key)
            if (cloud > 0) == (local > 0) and abs(cloud - local) <= 1:
                return
        self._written_at.pop(device_key, None)
        self.start_minutes(hass, coordinator, device_key, cloud)

    def sync_all(
        self,
        hass: HomeAssistant,
        coordinator: ImouDataUpdateCoordinator,
        *,
        poll_revs: dict[str, int] | None = None,
    ) -> None:
        """Resync every plug that exposes a countdown after a status poll.

        When ``poll_revs`` is set, skip devices whose write revision changed
        while the poll was in flight so a stale cloud reading cannot undo a
        successful set_value.
        """
        for device in coordinator.devices:
            if PARAM_COUNT_DOWN_SWITCH not in device.texts:
                continue
            device_key = imou_device_identifier(device)
            if poll_revs is not None and self._write_rev.get(
                device_key, 0
            ) != poll_revs.get(device_key, 0):
                continue
            self.sync_from_device(hass, coordinator, device)

    def async_unload(self) -> None:
        """Drop every timer when the config entry unloads."""
        for unsub in list(self._expire_unsub.values()):
            unsub()
        self._expire_unsub.clear()
        self._ends.clear()
        self._local_expired.clear()
        self._write_rev.clear()
        self._written_at.clear()
        self._maybe_stop_tick()

    def _arm(
        self,
        hass: HomeAssistant,
        coordinator: ImouDataUpdateCoordinator,
        device_key: str,
        end: datetime,
    ) -> None:
        self._ends[device_key] = end

        @callback
        def _expire(_now: datetime) -> None:
            self._expire_unsub.pop(device_key, None)
            self._ends.pop(device_key, None)
            self._local_expired.add(device_key)
            self._maybe_stop_tick()
            coordinator.async_update_listeners()

        self._expire_unsub[device_key] = async_track_point_in_utc_time(
            hass, _expire, end
        )
        self._ensure_tick(hass, coordinator)

    def _ensure_tick(
        self, hass: HomeAssistant, coordinator: ImouDataUpdateCoordinator
    ) -> None:
        if self._tick_unsub is not None:
            return

        @callback
        def _tick(_now: datetime) -> None:
            coordinator.async_update_listeners()

        self._tick_unsub = async_track_time_interval(hass, _tick, _TICK)

    def _maybe_stop_tick(self) -> None:
        if self._ends:
            return
        if self._tick_unsub is not None:
            self._tick_unsub()
            self._tick_unsub = None

    def _cancel_expire(self, device_key: str) -> None:
        unsub = self._expire_unsub.pop(device_key, None)
        if unsub is not None:
            unsub()
