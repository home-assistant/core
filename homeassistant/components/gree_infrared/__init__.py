"""Gree IR Remote integration for Home Assistant."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging
import math
from typing import TYPE_CHECKING, Any, Self

from infrared_protocols.commands.gree_ac import (
    MAX_TEMP,
    MAX_TEMP_F,
    MAX_TIMER_HOURS,
    MIN_TEMP,
    MIN_TEMP_F,
    MIN_TIMER_HOURS,
    YAP1F_REPORT_MAX_TEMP,
    GreeAcCommand,
    GreeAcFanSpeed,
    GreeAcFreshAir,
    GreeAcIFeelReport,
    GreeAcMode,
    GreeYap1fCommand,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_MODEL,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_entity_registry_updated_event,
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_HVAC_MODES,
    CONF_IFEEL_SENSOR_ENTITY_ID,
    DEFAULT_HVAC_MODES,
    ECONO_ALLOWED_MODES,
    HA_MODE_TO_LIB,
    MODEL_GENERIC,
    MODEL_YAP1F,
)

if TYPE_CHECKING:
    from .entity import GreeIrEmitterEntity

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CLIMATE, Platform.NUMBER, Platform.SELECT, Platform.SWITCH]

IFEEL_REPORT_INTERVAL = timedelta(minutes=10)
_EMITTER_ECHO_WINDOW = timedelta(seconds=2)
_MAX_PENDING_ECHOES = 8
_ACTIVE_SWING_V_POSITIONS = (1, 7, 9, 11)
_ACTIVE_SWING_H_POSITIONS = (1, 13)


@dataclass(slots=True)
class _PendingEcho:
    """Outgoing frame state retained briefly to identify IR receiver echoes."""

    seq: int
    state: GreeAcState
    expires_at: datetime | None = None


def _quantize_timer_hours(remaining_hours: float) -> float:
    """Quantize a positive remaining duration into 0.5 h steps (0.5..24.0)."""
    stepped = round(remaining_hours * 2) / 2
    return float(max(MIN_TIMER_HOURS, min(MAX_TIMER_HOURS, stepped)))


@dataclass(frozen=True, kw_only=True)
class GreeAcState:
    """The state a Gree frame carries.

    Every frame carries the whole state, so a frame changing one field has to
    resend every other field as the unit last had it.
    """

    power: bool = False
    mode: GreeAcMode = GreeAcMode.COOL
    temperature: int = MIN_TEMP
    fan: GreeAcFanSpeed = GreeAcFanSpeed.AUTO
    turbo: bool = False
    display: bool = True
    blow: bool = False
    swing_v: bool = False
    swing_h: bool = False
    sleep: bool = False
    anion: bool = False
    fresh_air: GreeAcFreshAir = GreeAcFreshAir.OFF
    timer_hours: float | None = None
    is_fahrenheit: bool = False
    received_fahrenheit_temperature: int | None = None
    econo: bool = False
    display_temp: int = 2
    ifeel: bool = False
    swing_v_position: int | None = None
    swing_h_position: int = 0

    @classmethod
    def from_command(cls, command: GreeAcCommand) -> Self:
        """Build the state a received frame describes."""
        if isinstance(command, GreeYap1fCommand):
            if command.is_fahrenheit:
                received_f: int | None = command.temperature
                temp_c = round(
                    TemperatureConverter.convert(
                        command.temperature,
                        UnitOfTemperature.FAHRENHEIT,
                        UnitOfTemperature.CELSIUS,
                    )
                )
                temp_c = max(MIN_TEMP, min(MAX_TEMP, temp_c))
            else:
                received_f = None
                temp_c = command.temperature
            return cls(
                power=command.power,
                mode=command.mode,
                temperature=temp_c,
                fan=command.fan,
                turbo=command.turbo,
                display=command.display,
                blow=command.blow,
                swing_v=command.swing_v,
                swing_h=command.swing_h,
                sleep=command.sleep,
                anion=command.anion,
                fresh_air=command.fresh_air,
                timer_hours=command.timer_hours,
                is_fahrenheit=bool(command.is_fahrenheit),
                received_fahrenheit_temperature=received_f,
                econo=command.econo and command.mode in ECONO_ALLOWED_MODES,
                display_temp=command.display_temp,
                ifeel=command.ifeel,
                swing_v_position=command.swing_v_position,
                swing_h_position=command.swing_h_position,
            )
        return cls(
            power=command.power,
            mode=command.mode,
            temperature=command.temperature,
            fan=command.fan,
            turbo=command.turbo,
            display=command.display,
            blow=command.blow,
            swing_v=command.swing_v,
            swing_h=command.swing_h,
            sleep=command.sleep,
            anion=command.anion,
            fresh_air=command.fresh_air,
            timer_hours=command.timer_hours,
        )

    def normalized_for_model(self, model: str = MODEL_GENERIC) -> Self:
        """Return state with model-specific vane fields normalized for transmission."""
        if model != MODEL_YAP1F:
            return self

        swing_v_pos = self.swing_v_position
        if self.swing_v and swing_v_pos not in (*_ACTIVE_SWING_V_POSITIONS, None):
            swing_v_pos = None
        elif (
            not self.swing_v
            and self.swing_h
            and swing_v_pos in _ACTIVE_SWING_V_POSITIONS
        ):
            swing_v_pos = 0

        swing_h_pos = self.swing_h_position
        if self.swing_h and swing_h_pos not in _ACTIVE_SWING_H_POSITIONS:
            swing_h_pos = 1
        elif (
            not self.swing_h
            and self.swing_v
            and swing_h_pos in _ACTIVE_SWING_H_POSITIONS
        ):
            swing_h_pos = 0

        if (
            swing_v_pos == self.swing_v_position
            and swing_h_pos == self.swing_h_position
        ):
            return self
        return replace(
            self,
            swing_v_position=swing_v_pos,
            swing_h_position=swing_h_pos,
        )

    def to_command(self, model: str = MODEL_GENERIC) -> GreeAcCommand:
        """Build the frame carrying this state for the selected remote model."""
        if model == MODEL_YAP1F:
            if self.is_fahrenheit:
                if self.received_fahrenheit_temperature is not None:
                    wire_temp = self.received_fahrenheit_temperature
                else:
                    wire_temp = round(
                        TemperatureConverter.convert(
                            self.temperature,
                            UnitOfTemperature.CELSIUS,
                            UnitOfTemperature.FAHRENHEIT,
                        )
                    )
                wire_temp = max(MIN_TEMP_F, min(MAX_TEMP_F, wire_temp))
            else:
                wire_temp = max(MIN_TEMP, min(MAX_TEMP, self.temperature))

            normalized = self.normalized_for_model(model)

            return GreeYap1fCommand(
                power=normalized.power,
                mode=normalized.mode,
                temperature=wire_temp,
                fan=normalized.fan,
                swing_v=normalized.swing_v,
                swing_h=normalized.swing_h,
                swing_v_position=normalized.swing_v_position,
                swing_h_position=normalized.swing_h_position,
                is_fahrenheit=normalized.is_fahrenheit,
                econo=normalized.econo,
                display_temp=normalized.display_temp,
                turbo=normalized.turbo,
                display=normalized.display,
                blow=normalized.blow,
                sleep=normalized.sleep,
                timer_hours=normalized.timer_hours,
                anion=normalized.anion,
                fresh_air=normalized.fresh_air,
                ifeel=normalized.ifeel,
            )

        return GreeAcCommand(
            power=self.power,
            mode=self.mode,
            temperature=self.temperature,
            fan=self.fan,
            swing_v=self.swing_v,
            swing_h=self.swing_h,
            turbo=self.turbo,
            display=self.display,
            blow=self.blow,
            sleep=self.sleep,
            timer_hours=self.timer_hours,
            anion=self.anion,
            fresh_air=self.fresh_air,
        )


type GreeIrConfigEntry = ConfigEntry[GreeIrRuntimeData]


@dataclass
class GreeIrRuntimeData:
    """Runtime data for a Gree IR config entry."""

    hass: HomeAssistant
    entry: GreeIrConfigEntry
    model: str
    configured_modes: tuple[GreeAcMode, ...]
    ac_state: GreeAcState
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    timer_deadline: datetime | None = None
    timer_device_deadline: datetime | None = None
    timer_expiry_power: bool | None = None
    timer_restored: bool = False
    ifeel_live: bool = False
    last_ifeel_report: int | None = None
    last_ifeel_report_time: datetime | None = None
    _timer_expiry_unsub: CALLBACK_TYPE | None = None
    _listeners: set[CALLBACK_TYPE] = field(default_factory=set)
    _senders: list[GreeIrEmitterEntity] = field(default_factory=list)
    _last_signal: InfraredReceivedSignal | None = None
    _last_signal_recognized: bool = False
    _signal_seq: int = 0
    _pending_echoes: deque[_PendingEcho] = field(
        default_factory=lambda: deque(maxlen=_MAX_PENDING_ECHOES)
    )
    _echo_seq: int = 0
    _latest_sent_echo_seq: int = 0
    _ifeel_sensor_configured: str | None = None
    _ifeel_sensor_entity_id: str | None = None
    _ifeel_last_value: int | None = None
    _ifeel_report_pending: bool = False
    _ifeel_closed: bool = False
    _ifeel_tasks: set[asyncio.Task[None]] = field(default_factory=set)
    _ifeel_sensor_unsubs: list[CALLBACK_TYPE] = field(default_factory=list)
    _ifeel_heartbeat_unsub: CALLBACK_TYPE | None = None

    @property
    def is_yap1f(self) -> bool:
        """Return whether the YAP1F wire profile is configured."""
        return self.model == MODEL_YAP1F

    @property
    def has_received_signal(self) -> bool:
        """Return whether a physical-remote signal has already been applied."""
        return self._signal_seq > 0

    @callback
    def register_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Register an entity listener notified whenever ac_state updates."""
        self._listeners.add(listener)

        @callback
        def _remove() -> None:
            self._listeners.discard(listener)

        return _remove

    @callback
    def notify_listeners(self) -> None:
        """Notify all registered entities that ac_state changed."""
        for listener in tuple(self._listeners):
            listener()

    @callback
    def register_sender(self, entity: GreeIrEmitterEntity) -> CALLBACK_TYPE:
        """Register an active emitter consumer entity for background I-Feel sends."""
        self._senders.append(entity)

        @callback
        def _remove() -> None:
            if entity in self._senders:
                self._senders.remove(entity)

        return _remove

    @callback
    def update_ifeel_live(self) -> None:
        """Update whether the unit last saw power=True and ifeel=True."""
        self.ifeel_live = self.is_yap1f and self.ac_state.ifeel and self.ac_state.power

    def remaining_timer_hours(self) -> float | None:
        """Return the remaining timer duration quantized for wire transmission."""
        if self.timer_deadline is None:
            return None
        remaining = (self.timer_deadline - dt_util.utcnow()).total_seconds() / 3600
        if remaining <= 0:
            return None
        return _quantize_timer_hours(remaining)

    @callback
    def cancel_timer_expiry(self) -> None:
        """Cancel any scheduled timer expiry callback."""
        if self._timer_expiry_unsub is not None:
            self._timer_expiry_unsub()
            self._timer_expiry_unsub = None

    @callback
    def schedule_timer_expiry(self) -> None:
        """Schedule automatic expiry when the active device timer deadline elapses."""
        self.cancel_timer_expiry()
        target = self.timer_device_deadline or self.timer_deadline
        if target is None:
            return

        @callback
        def _on_deadline(now: datetime) -> None:
            self._timer_expiry_unsub = None
            self.entry.async_create_background_task(
                self.hass,
                self._async_handle_timer_expiry(),
                "gree_infrared_timer_expiry",
            )

        self._timer_expiry_unsub = async_track_point_in_utc_time(
            self.hass, _on_deadline, target
        )

    @callback
    def reconcile_overdue_timer_locked(self) -> bool:
        """Apply an overdue timer transition while holding send_lock."""
        target = self.timer_device_deadline or self.timer_deadline
        if target is None or dt_util.utcnow() < target:
            return False
        expired_power = (
            self.timer_expiry_power
            if self.timer_expiry_power is not None
            else not self.ac_state.power
        )
        self.ac_state = replace(self.ac_state, power=expired_power, timer_hours=None)
        self.timer_deadline = None
        self.timer_device_deadline = None
        self.timer_expiry_power = None
        self.cancel_timer_expiry()
        self.update_ifeel_live()
        return True

    async def _async_handle_timer_expiry(self) -> None:
        """Publish timer expiry under send_lock."""
        async with self.send_lock:
            if self.reconcile_overdue_timer_locked():
                self.notify_listeners()

    async def async_send_changes(
        self,
        sender: GreeIrEmitterEntity,
        changes: dict[str, Any] | Callable[[GreeAcState], dict[str, Any]],
        *,
        timer_changed: bool = False,
        clear_received_fahrenheit: bool = False,
    ) -> None:
        """Send a frame applying changes to shared state under send_lock."""
        async with self.send_lock:
            expired = self.reconcile_overdue_timer_locked()
            resolved = changes(self.ac_state) if callable(changes) else changes
            requested_timer_expired = (
                not timer_changed
                and self.timer_deadline is not None
                and dt_util.utcnow() >= self.timer_deadline
            )
            expired_power = (
                self.timer_expiry_power
                if self.timer_expiry_power is not None
                else not self.ac_state.power
            )
            candidate = replace(self.ac_state, **resolved)
            if clear_received_fahrenheit:
                candidate = replace(candidate, received_fahrenheit_temperature=None)
            if not timer_changed:
                if requested_timer_expired:
                    candidate = replace(candidate, timer_hours=None)
                    if "power" not in resolved:
                        candidate = replace(candidate, power=expired_power)
                else:
                    candidate = replace(
                        candidate, timer_hours=self.remaining_timer_hours()
                    )
            normalized = candidate.normalized_for_model(self.model)
            norm_updates: dict[str, Any] = {}
            if normalized.swing_v_position != candidate.swing_v_position:
                norm_updates["swing_v_position"] = normalized.swing_v_position
            if normalized.swing_h_position != candidate.swing_h_position:
                norm_updates["swing_h_position"] = normalized.swing_h_position
            sent_timer_hours = normalized.timer_hours
            signal_seq = self._signal_seq
            command = normalized.to_command(self.model)
            self._prune_expired_echoes(dt_util.utcnow())
            self._echo_seq += 1
            pending_echo = _PendingEcho(
                seq=self._echo_seq,
                state=self._received_state_from_command(command),
            )
            self._pending_echoes.append(pending_echo)
            try:
                await sender.async_send_ir_command(command)
            except HomeAssistantError:
                if pending_echo in self._pending_echoes:
                    self._pending_echoes.remove(pending_echo)
                if expired:
                    self.notify_listeners()
                raise
            pending_echo.expires_at = dt_util.utcnow() + _EMITTER_ECHO_WINDOW
            self._latest_sent_echo_seq = max(
                self._latest_sent_echo_seq, pending_echo.seq
            )
            # Only the fields asked for are written back: a frame from the remote
            # may have landed while this one was going out, and the rest of what it
            # carries is not this call's to undo.
            self.ac_state = replace(self.ac_state, **resolved)
            if norm_updates and self._signal_seq == signal_seq:
                self.ac_state = replace(self.ac_state, **norm_updates)
            if (
                requested_timer_expired
                and "power" not in resolved
                and self._signal_seq == signal_seq
            ):
                self.ac_state = replace(self.ac_state, power=expired_power)
            if clear_received_fahrenheit:
                self.ac_state = replace(
                    self.ac_state, received_fahrenheit_temperature=None
                )
            if timer_changed or self._signal_seq == signal_seq:
                if not timer_changed:
                    self.ac_state = replace(self.ac_state, timer_hours=sent_timer_hours)
                if self.ac_state.timer_hours is not None:
                    # Track the quantized device expiry separately from the requested
                    # deadline so repeated unrelated sends never postpone expiry.
                    device_deadline = dt_util.utcnow() + timedelta(
                        hours=self.ac_state.timer_hours
                    )
                    if timer_changed or self.timer_deadline is None:
                        self.timer_deadline = device_deadline
                    self.timer_device_deadline = device_deadline
                    self.timer_expiry_power = not self.ac_state.power
                else:
                    self.timer_deadline = None
                    self.timer_device_deadline = None
                    self.timer_expiry_power = None
                self.schedule_timer_expiry()
            self.update_ifeel_live()
            self.notify_listeners()
            await self._async_send_ifeel_report_locked(sender)

    async def async_record_changes(
        self,
        changes: dict[str, Any],
        *,
        clear_received_fahrenheit: bool = False,
    ) -> None:
        """Record fields changed while the unit is off without sending IR."""
        async with self.send_lock:
            self.reconcile_overdue_timer_locked()
            candidate = replace(self.ac_state, **changes)
            if clear_received_fahrenheit:
                candidate = replace(candidate, received_fahrenheit_temperature=None)
            self.ac_state = candidate
            self.notify_listeners()

    def _received_state_from_command(self, command: GreeAcCommand) -> GreeAcState:
        """Convert a decoded or encoded command into normalized runtime state."""
        state = GreeAcState.from_command(command)
        if command.mode not in self.configured_modes:
            state = replace(state, mode=self.ac_state.mode)
        if not state.power or state.mode in (GreeAcMode.AUTO, GreeAcMode.FAN_ONLY):
            state = replace(state, sleep=False)
        return state

    def _prune_expired_echoes(self, now: datetime) -> None:
        """Drop outgoing echo entries whose detection window has elapsed."""
        kept = [
            pending
            for pending in self._pending_echoes
            if pending.expires_at is None or now <= pending.expires_at
        ]
        if len(kept) != len(self._pending_echoes):
            self._pending_echoes.clear()
            self._pending_echoes.extend(kept)

    def _consume_matching_echo(
        self, state: GreeAcState, now: datetime
    ) -> tuple[bool, bool]:
        """Consume a matching recent outgoing frame, returning (is_echo, is_stale)."""
        self._prune_expired_echoes(now)
        matched: _PendingEcho | None = None
        for pending in self._pending_echoes:
            if pending.state == state:
                matched = pending
                break
        if matched is None:
            return False, False
        self._pending_echoes.remove(matched)
        is_stale = matched.seq < self._latest_sent_echo_seq or any(
            pending.seq > matched.seq for pending in self._pending_echoes
        )
        return True, is_stale

    @callback
    def apply_received_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Decode and apply a received IR signal once across all entities."""
        if signal is self._last_signal:
            return self._last_signal_recognized

        if self.is_yap1f:
            command: GreeAcCommand | None = GreeYap1fCommand.from_raw_timings(
                signal.timings
            )
        elif GreeYap1fCommand.from_raw_timings(signal.timings) is not None:
            command = None
        else:
            command = GreeAcCommand.from_raw_timings(signal.timings)

        if command is None:
            self._last_signal = signal
            self._last_signal_recognized = False
            return False

        if command.mode not in self.configured_modes:
            if command.power:
                self._last_signal = signal
                self._last_signal_recognized = True
                return True

        state = self._received_state_from_command(command)
        now = dt_util.utcnow()
        is_echo, is_stale_echo = self._consume_matching_echo(state, now)
        if is_echo and is_stale_echo:
            self._last_signal = signal
            self._last_signal_recognized = True
            return True

        self.ac_state = state
        if state.timer_hours is not None:
            deadline = now + timedelta(hours=state.timer_hours)
            if not is_echo or self.timer_deadline is None:
                self.timer_deadline = deadline
            self.timer_device_deadline = deadline
            self.timer_expiry_power = not state.power
        else:
            self.timer_deadline = None
            self.timer_device_deadline = None
            self.timer_expiry_power = None
        self.schedule_timer_expiry()
        self.update_ifeel_live()
        self._last_signal = signal
        self._last_signal_recognized = True
        if not is_echo:
            self._signal_seq += 1
        self.notify_listeners()
        return True

    def _ifeel_sensor_celsius(self) -> int | None:
        """Return the I-Feel sensor reading in whole clamped Celsius, if valid."""
        if self._ifeel_sensor_entity_id is None:
            return None
        sensor = self.hass.states.get(self._ifeel_sensor_entity_id)
        if sensor is None or sensor.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        try:
            value = float(sensor.state)
        except ValueError:
            return None
        unit = sensor.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        if unit not in TemperatureConverter.VALID_UNITS or not math.isfinite(value):
            return None
        celsius = TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS)
        return int(max(0, min(YAP1F_REPORT_MAX_TEMP, round(celsius))))

    async def _async_send_ifeel_report_locked(
        self, sender: GreeIrEmitterEntity | None = None
    ) -> None:
        """Send the I-Feel temperature report while holding send_lock."""
        if self._ifeel_closed or not self.ifeel_live:
            return
        if (temperature := self._ifeel_sensor_celsius()) is None:
            return
        target = sender or (self._senders[0] if self._senders else None)
        if target is None:
            return
        try:
            await target.async_send_ir_command(
                GreeAcIFeelReport(temperature=temperature)
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Gree I-Feel temperature report send failed: %s", err)
            return
        self._ifeel_last_value = temperature
        self.last_ifeel_report = temperature
        self.last_ifeel_report_time = dt_util.utcnow()

    async def _async_send_ifeel_report(self) -> None:
        """Coalesced background task to send pending I-Feel reports."""
        async with self.send_lock:
            while self._ifeel_report_pending and not self._ifeel_closed:
                self._ifeel_report_pending = False
                await self._async_send_ifeel_report_locked()

    @callback
    def _schedule_ifeel_report(self) -> None:
        """Schedule a background I-Feel report when live and a sensor is configured."""
        if (
            self._ifeel_closed
            or self._ifeel_sensor_entity_id is None
            or not self.ifeel_live
        ):
            return
        self._ifeel_report_pending = True
        if self._ifeel_tasks:
            return
        task = self.entry.async_create_background_task(
            self.hass,
            self._async_send_ifeel_report(),
            "gree_infrared_ifeel_report",
        )
        self._ifeel_tasks.add(task)
        task.add_done_callback(self._ifeel_tasks.discard)

    @callback
    def _ifeel_unbind_sensor(self) -> None:
        """Drop listeners tied to the current I-Feel sensor entity ID."""
        for unsub in self._ifeel_sensor_unsubs:
            unsub()
        self._ifeel_sensor_unsubs.clear()

    @callback
    def _ifeel_bind_sensor(self) -> None:
        """Track state and entity-registry updates for the I-Feel sensor."""
        self._ifeel_unbind_sensor()
        entity_id = self._ifeel_sensor_entity_id
        if entity_id is None:
            return

        @callback
        def _handle_sensor_change(event: Event[EventStateChangedData]) -> None:
            value = self._ifeel_sensor_celsius()
            if value is None or value == self._ifeel_last_value:
                self._ifeel_last_value = value
                return
            self._ifeel_last_value = value
            self._schedule_ifeel_report()

        @callback
        def _handle_registry_update(
            event: Event[er.EventEntityRegistryUpdatedData],
        ) -> None:
            if event.data["action"] != "update" or "entity_id" not in event.data.get(
                "changes", {}
            ):
                return
            new_entity_id = event.data["entity_id"]
            old_entity_id = event.data["old_entity_id"]
            self._ifeel_sensor_entity_id = new_entity_id
            # Persist entity-ID renames in entry.data while keeping registry UUIDs intact.
            if self.entry.data.get(CONF_IFEEL_SENSOR_ENTITY_ID) == old_entity_id:
                self._ifeel_sensor_configured = new_entity_id
                self.hass.config_entries.async_update_entry(
                    self.entry,
                    data={
                        **self.entry.data,
                        CONF_IFEEL_SENSOR_ENTITY_ID: new_entity_id,
                    },
                )
            self._ifeel_bind_sensor()

        self._ifeel_sensor_unsubs = [
            async_track_state_change_event(
                self.hass, [entity_id], _handle_sensor_change
            ),
            async_track_entity_registry_updated_event(
                self.hass, [entity_id], _handle_registry_update
            ),
        ]
        value = self._ifeel_sensor_celsius()
        if value is not None and value != self._ifeel_last_value:
            self._ifeel_last_value = value
            self._schedule_ifeel_report()

    @callback
    def setup_ifeel_reports(self) -> None:
        """Start tracking the configured YAP1F I-Feel sensor if any."""
        if not self.is_yap1f:
            return
        configured = self.entry.data.get(CONF_IFEEL_SENSOR_ENTITY_ID)
        if not configured:
            return
        self._ifeel_sensor_configured = configured
        self._ifeel_sensor_entity_id = er.async_resolve_entity_id(
            er.async_get(self.hass), configured
        )
        if self._ifeel_sensor_entity_id is None:
            _LOGGER.warning(
                "I-Feel sensor %s does not exist; no reports will be sent",
                configured,
            )
            return
        self._ifeel_last_value = self._ifeel_sensor_celsius()
        self._ifeel_bind_sensor()

        @callback
        def _handle_heartbeat(now: datetime) -> None:
            self._schedule_ifeel_report()

        self._ifeel_heartbeat_unsub = async_track_time_interval(
            self.hass, _handle_heartbeat, IFEEL_REPORT_INTERVAL
        )

    @callback
    def teardown(self) -> None:
        """Cancel timer, I-Feel tasks, and listeners on entry unload."""
        self._ifeel_closed = True
        self._ifeel_report_pending = False
        for task in list(self._ifeel_tasks):
            task.cancel()
        self._ifeel_tasks.clear()
        self._ifeel_unbind_sensor()
        if self._ifeel_heartbeat_unsub is not None:
            self._ifeel_heartbeat_unsub()
            self._ifeel_heartbeat_unsub = None
        self.cancel_timer_expiry()


async def async_setup_entry(hass: HomeAssistant, entry: GreeIrConfigEntry) -> None:
    """Set up Gree IR from a config entry."""
    configured_modes = tuple(
        HA_MODE_TO_LIB[HVACMode(mode)]
        for mode in entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
    )
    model = entry.data.get(CONF_MODEL, MODEL_GENERIC)
    runtime_data = GreeIrRuntimeData(
        hass=hass,
        entry=entry,
        model=model,
        configured_modes=configured_modes,
        ac_state=GreeAcState(mode=configured_modes[0]),
    )
    entry.runtime_data = runtime_data
    runtime_data.setup_ifeel_reports()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GreeIrConfigEntry) -> None:
    """Unload a Gree IR config entry."""
    entry.runtime_data.teardown()
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
