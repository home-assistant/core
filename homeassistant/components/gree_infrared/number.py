"""Number platform for Gree IR integration — Gree AC countdown timer."""

from dataclasses import replace
from datetime import timedelta
from typing import override

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import GreeIrConfigEntry
from .const import CONF_INFRARED_EMITTER_ENTITY_ID, CONF_INFRARED_RECEIVER_ENTITY_ID
from .entity import GreeIrEmitterEntity

PARALLEL_UPDATES = 1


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
    _attr_native_max_value = 24.0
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

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed timer value across restarts."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime_data.register_listener(self._sync_from_runtime_data)
        )
        self.async_on_remove(self._runtime_data.register_sender(self))

        value: float | None = None
        if (
            last_number_data := await self.async_get_last_number_data()
        ) is not None and last_number_data.native_value is not None:
            value = float(last_number_data.native_value)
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
            value is not None
            and not self._runtime_data.timer_restored
            and self._runtime_data.timer_deadline is None
            and 0.0 <= value <= 24.0
            and (value * 2) % 1 == 0
        ):
            timer_hours = None if value == 0.0 else value
            self._attr_native_value = value
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, timer_hours=timer_hours
            )
            if timer_hours is not None:
                self._runtime_data.timer_deadline = dt_util.utcnow() + timedelta(
                    hours=timer_hours
                )
                self._runtime_data.timer_expiry_power = (
                    not self._runtime_data.ac_state.power
                )
                self._runtime_data.schedule_timer_expiry()

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Send a frame updating the countdown timer (0 clears the timer)."""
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
