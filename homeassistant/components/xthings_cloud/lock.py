"""Lock platform for Xthings Cloud."""

from typing import Any, override

from homeassistant.components.lock import LockEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .coordinator import XthingsCloudConfigEntry
from .entity import XthingsCloudEntity

# The lock reports a command 8-18 s after it is sent. Show the target state as
# locking or unlocking until then, and give up after this many seconds.
TRANSITION_TIMEOUT = 60


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XthingsCloudConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up lock platform."""
    coordinator = entry.runtime_data
    entities = [
        XthingsCloudLock(coordinator, device_id, device_data)
        for device_id, device_data in coordinator.data.items()
        if device_data["type"] == "lock"
    ]
    async_add_entities(entities)


class XthingsCloudLock(XthingsCloudEntity, LockEntity):
    """Xthings Cloud lock entity."""

    _cancel_transition_timeout: CALLBACK_TYPE | None = None
    _transition: object | None = None

    @property
    @override
    def is_locked(self) -> bool | None:
        """Return true if lock is locked."""
        return self.device_data["status"].get("locked")

    @property
    @override
    def is_jammed(self) -> bool | None:
        """Return true if lock is jammed."""
        return self.device_data["status"].get("jammed")

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the device."""
        await self._async_send_command(lock=True)

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the device."""
        await self._async_send_command(lock=False)

    async def _async_send_command(self, *, lock: bool) -> None:
        """Send a lock or unlock command and show the transition."""
        # A command for the state the lock is already in is not reported back,
        # so only show a transition when the state will change. Either way the
        # latest command replaces any earlier transition.
        if self.is_locked is not lock:
            self._start_transition(lock=lock)
        elif self.is_locking or self.is_unlocking:
            self._end_transition()
            self.async_write_ha_state()
        transition = self._transition
        try:
            if lock:
                await self.coordinator.client.async_lock_lock(self._device_id)
            else:
                await self.coordinator.client.async_lock_unlock(self._device_id)
        except Exception:
            # Only end the transition this command started, not a newer one.
            if transition is not None and transition is self._transition:
                self._end_transition()
                self.async_write_ha_state()
            raise

    @callback
    def _start_transition(self, *, lock: bool) -> None:
        """Show the lock as locking or unlocking."""
        self._end_transition()
        self._transition = object()
        self._attr_is_locking = lock
        self._attr_is_unlocking = not lock
        self._cancel_transition_timeout = async_call_later(
            self.hass, TRANSITION_TIMEOUT, self._transition_timed_out
        )
        self.async_write_ha_state()

    @callback
    def _end_transition(self) -> None:
        """Stop showing the lock as locking or unlocking."""
        self._transition = None
        self._attr_is_locking = False
        self._attr_is_unlocking = False
        if self._cancel_transition_timeout:
            self._cancel_transition_timeout()
            self._cancel_transition_timeout = None

    @callback
    def _transition_timed_out(self, _now: Any) -> None:
        """Show the last known state if the lock never reported the change."""
        self._cancel_transition_timeout = None
        self._end_transition()
        self.async_write_ha_state()
        self.coordinator.config_entry.async_create_background_task(
            self.hass,
            self.coordinator.async_request_refresh(),
            "xthings_cloud lock transition refresh",
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """End the transition once the lock reports the new state."""
        if self._device_id not in self.coordinator.data:
            self._end_transition()
            super()._handle_coordinator_update()
            return
        status = self.device_data["status"]
        if (
            status.get("jammed")
            or (self.is_locking and status.get("locked") is True)
            or (self.is_unlocking and status.get("locked") is False)
        ):
            self._end_transition()
        super()._handle_coordinator_update()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel the transition timeout."""
        self._end_transition()
        await super().async_will_remove_from_hass()
