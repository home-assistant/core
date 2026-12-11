"""Number platform for Gree IR integration — Gree AC countdown timer."""

from dataclasses import dataclass, replace
from datetime import timedelta
import math
from typing import Any, Self, override

from infrared_protocols.commands.gree_ac import MAX_TIMER_HOURS

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.number import (
    NumberExtraStoredData,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import GreeIrConfigEntry
from .const import (
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DOMAIN,
)
from .entity import GreeIrEmitterEntity

PARALLEL_UPDATES = 1


@dataclass(kw_only=True)
class _GreeAcTimerExtraStoredData(NumberExtraStoredData):
    """Extra data restored alongside the timer number entity."""

    timer_deadline: str | None = None
    timer_device_deadline: str | None = None
    timer_expiry_power: bool | None = None

    @classmethod
    @override
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize stored data from a dict."""
        if (number_data := NumberExtraStoredData.from_dict(restored)) is None:
            return None
        timer_deadline = restored.get("timer_deadline")
        timer_device_deadline = restored.get("timer_device_deadline")
        timer_expiry_power = restored.get("timer_expiry_power")
        if not (
            (timer_deadline is None or isinstance(timer_deadline, str))
            and (
                timer_device_deadline is None or isinstance(timer_device_deadline, str)
            )
            and (timer_expiry_power is None or isinstance(timer_expiry_power, bool))
        ):
            return None
        return cls(
            **number_data.as_dict(),
            timer_deadline=timer_deadline,
            timer_device_deadline=timer_device_deadline,
            timer_expiry_power=timer_expiry_power,
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the timer number entity."""
    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            [
                GreeAcTimerNumberWithReceiver(
                    entry, emitter_entity_id, receiver_entity_id
                )
            ]
        )
    else:
        async_add_entities([GreeAcTimerNumber(entry, emitter_entity_id)])


class GreeAcTimerNumber(GreeIrEmitterEntity, RestoreNumber):
    """Countdown timer in hours; 0 means off (wire value None)."""

    _attr_assumed_state = True
    _attr_translation_key = "timer_hours"
    _attr_native_min_value = 0.0
    _attr_native_max_value = float(MAX_TIMER_HOURS)
    _attr_native_step = 0.5
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_mode = NumberMode.SLIDER

    def __init__(self, entry: GreeIrConfigEntry, emitter_entity_id: str) -> None:
        """Initialize the timer number entity."""
        super().__init__(entry, unique_id_suffix="timer_hours")
        self._infrared_emitter_entity_id = emitter_entity_id
        self._attr_native_value = self._current_value()

    def _current_value(self) -> float:
        timer_hours = self._runtime_data.ac_state.timer_hours
        return timer_hours if timer_hours is not None else 0.0

    @callback
    def _sync_from_runtime_data(self) -> None:
        """Sync timer number from shared runtime ac_state."""
        self._attr_native_value = self._current_value()
        self.async_write_ha_state()

    @property
    @override
    def extra_restore_state_data(self) -> _GreeAcTimerExtraStoredData:
        """Return extra data to be restored alongside the timer entity."""
        return _GreeAcTimerExtraStoredData(
            **super().extra_restore_state_data.as_dict(),
            timer_deadline=(
                self._runtime_data.timer_deadline.isoformat()
                if self._runtime_data.timer_deadline is not None
                else None
            ),
            timer_device_deadline=(
                self._runtime_data.timer_device_deadline.isoformat()
                if self._runtime_data.timer_device_deadline is not None
                else None
            ),
            timer_expiry_power=self._runtime_data.timer_expiry_power,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed timer value across restarts."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime_data.register_listener(self._sync_from_runtime_data)
        )
        self.async_on_remove(self._runtime_data.register_sender(self))

        if (
            self._runtime_data.timer_restored
            or self._runtime_data.timer_deadline is not None
            or self._runtime_data.has_received_signal
        ):
            self._attr_native_value = self._current_value()
            return

        restored_extra: _GreeAcTimerExtraStoredData | None = None
        value: float | None = None
        if (last_extra := await self.async_get_last_extra_data()) is not None:
            restored_extra = _GreeAcTimerExtraStoredData.from_dict(last_extra.as_dict())
        if restored_extra is not None and restored_extra.native_value is not None:
            value = float(restored_extra.native_value)
        elif (
            last_state := await self.async_get_last_state()
        ) is not None and last_state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            try:
                value = float(last_state.state)
            except ValueError:
                return
        if (
            value is None
            or not math.isfinite(value)
            or not 0.0 <= value <= MAX_TIMER_HOURS
            or (value * 2) % 1 != 0
        ):
            return

        timer_hours = None if value == 0.0 else value
        if timer_hours is None:
            self._attr_native_value = 0.0
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, timer_hours=None
            )
            self._runtime_data.timer_restored = True
            return

        if restored_extra is not None and restored_extra.timer_deadline is not None:
            if (
                parsed := dt_util.parse_datetime(restored_extra.timer_deadline)
            ) is None:
                return
            deadline = dt_util.as_utc(parsed)
        else:
            deadline = dt_util.utcnow() + timedelta(hours=timer_hours)

        device_deadline = (
            dt_util.as_utc(parsed)
            if restored_extra is not None
            and restored_extra.timer_device_deadline is not None
            and (parsed := dt_util.parse_datetime(restored_extra.timer_device_deadline))
            is not None
            else deadline
        )
        restored_power = (
            not restored_extra.timer_expiry_power
            if restored_extra is not None
            and restored_extra.timer_expiry_power is not None
            else self._runtime_data.ac_state.power
        )
        expiry_power = (
            restored_extra.timer_expiry_power
            if restored_extra is not None
            and restored_extra.timer_expiry_power is not None
            else not self._runtime_data.ac_state.power
        )

        self._runtime_data.ac_state = replace(
            self._runtime_data.ac_state,
            power=restored_power,
            timer_hours=timer_hours,
        )
        self._runtime_data.timer_deadline = deadline
        self._runtime_data.timer_device_deadline = device_deadline
        self._runtime_data.timer_expiry_power = expiry_power
        self._runtime_data.timer_restored = True
        if self._runtime_data.reconcile_overdue_timer_locked():
            self._runtime_data.notify_listeners()
        else:
            self._runtime_data.update_ifeel_live()
            self._runtime_data.schedule_timer_expiry()
            self._runtime_data.notify_listeners()
        self._attr_native_value = self._current_value()

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Send a frame updating the countdown timer (0 clears the timer)."""
        if (
            not math.isfinite(value)
            or not 0.0 <= value <= MAX_TIMER_HOURS
            or (value * 2) % 1 != 0
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_timer_step",
            )
        timer_hours = None if value == 0.0 else float(value)
        await self._runtime_data.async_send_changes(
            self, {"timer_hours": timer_hours}, timer_changed=True
        )


class GreeAcTimerNumberWithReceiver(GreeAcTimerNumber, InfraredReceiverConsumerEntity):
    """A Gree AC timer number that also tracks a configured infrared receiver."""

    def __init__(
        self, entry: GreeIrConfigEntry, emitter_entity_id: str, receiver_entity_id: str
    ) -> None:
        """Initialize the timer number with a receiver."""
        super().__init__(entry, emitter_entity_id)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update state from a physical remote signal."""
        return self._runtime_data.apply_received_signal(signal)
