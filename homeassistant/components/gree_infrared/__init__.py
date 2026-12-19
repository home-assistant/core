"""Gree IR Remote integration for Home Assistant."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Self

from infrared_protocols.commands.gree_ac import (
    MAX_TEMP,
    MAX_TEMP_F,
    MIN_TEMP,
    MIN_TEMP_F,
    GreeAcCommand,
    GreeAcFanSpeed,
    GreeAcFreshAir,
    GreeAcMode,
    GreeYap1fCommand,
    GreeYap1fHorizontalSwing,
    GreeYap1fVerticalSwing,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MODEL, Platform, UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_HVAC_MODES,
    DEFAULT_HVAC_MODES,
    HA_MODE_TO_LIB,
    MODEL_GENERIC,
    MODEL_YAP1F,
)

if TYPE_CHECKING:
    from .entity import GreeIrEmitterEntity

type GreeCommand = GreeAcCommand | GreeYap1fCommand

PLATFORMS = [Platform.CLIMATE, Platform.SELECT, Platform.SWITCH]

_EMITTER_ECHO_WINDOW = timedelta(seconds=2)
_MAX_PENDING_ECHOES = 8
_ACTIVE_SWING_V_POSITIONS = (
    GreeYap1fVerticalSwing.FULL_SWING,
    GreeYap1fVerticalSwing.LOW_SWING,
    GreeYap1fVerticalSwing.MIDDLE_SWING,
    GreeYap1fVerticalSwing.HIGH_SWING,
)
_ACTIVE_SWING_H_POSITIONS = (
    GreeYap1fHorizontalSwing.FULL_SWING,
    GreeYap1fHorizontalSwing.SWING_13,
)


@dataclass(slots=True)
class _PendingEcho:
    """Outgoing frame state retained briefly to identify IR receiver echoes."""

    seq: int
    state: GreeAcState
    expires_at: datetime | None = None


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
    is_fahrenheit: bool = False
    received_fahrenheit_temperature: int | None = None
    swing_v_position: GreeYap1fVerticalSwing | None = None
    swing_h_position: GreeYap1fHorizontalSwing = GreeYap1fHorizontalSwing.STOP

    @classmethod
    def from_command(cls, command: GreeCommand) -> Self:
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
                is_fahrenheit=command.is_fahrenheit,
                received_fahrenheit_temperature=received_f,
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
            swing_v_pos = GreeYap1fVerticalSwing.STOP

        swing_h_pos = self.swing_h_position
        if self.swing_h and swing_h_pos not in _ACTIVE_SWING_H_POSITIONS:
            swing_h_pos = GreeYap1fHorizontalSwing.FULL_SWING
        elif (
            not self.swing_h
            and self.swing_v
            and swing_h_pos in _ACTIVE_SWING_H_POSITIONS
        ):
            swing_h_pos = GreeYap1fHorizontalSwing.STOP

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

    def to_command(self, model: str = MODEL_GENERIC) -> GreeCommand:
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
                turbo=normalized.turbo,
                display=normalized.display,
                blow=normalized.blow,
                sleep=normalized.sleep,
                anion=normalized.anion,
                fresh_air=normalized.fresh_air,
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
    _listeners: set[CALLBACK_TYPE] = field(default_factory=set)
    _last_signal: InfraredReceivedSignal | None = None
    _last_signal_recognized: bool = False
    _signal_seq: int = 0
    _pending_echoes: deque[_PendingEcho] = field(
        default_factory=lambda: deque(maxlen=_MAX_PENDING_ECHOES)
    )
    _echo_seq: int = 0
    _latest_sent_echo_seq: int = 0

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

    async def async_send_changes(
        self,
        sender: GreeIrEmitterEntity,
        changes: dict[str, Any] | Callable[[GreeAcState], dict[str, Any]],
        *,
        clear_received_fahrenheit: bool = False,
    ) -> None:
        """Send a frame applying changes to shared state under send_lock."""
        async with self.send_lock:
            resolved = changes(self.ac_state) if callable(changes) else changes
            candidate = replace(self.ac_state, **resolved)
            if clear_received_fahrenheit:
                candidate = replace(candidate, received_fahrenheit_temperature=None)
            normalized = candidate.normalized_for_model(self.model)
            norm_updates: dict[str, Any] = {}
            if normalized.swing_v_position != candidate.swing_v_position:
                norm_updates["swing_v_position"] = normalized.swing_v_position
            if normalized.swing_h_position != candidate.swing_h_position:
                norm_updates["swing_h_position"] = normalized.swing_h_position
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
            if clear_received_fahrenheit:
                self.ac_state = replace(
                    self.ac_state, received_fahrenheit_temperature=None
                )
            self.notify_listeners()

    async def async_record_changes(
        self,
        changes: dict[str, Any],
        *,
        clear_received_fahrenheit: bool = False,
    ) -> None:
        """Record fields changed while the unit is off without sending IR."""
        async with self.send_lock:
            candidate = replace(self.ac_state, **changes)
            if clear_received_fahrenheit:
                candidate = replace(candidate, received_fahrenheit_temperature=None)
            self.ac_state = candidate
            self.notify_listeners()

    def _received_state_from_command(self, command: GreeCommand) -> GreeAcState:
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

        command: GreeCommand | None
        if self.is_yap1f:
            command = GreeYap1fCommand.from_raw_timings(signal.timings)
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
        self._last_signal = signal
        self._last_signal_recognized = True
        if not is_echo:
            self._signal_seq += 1
        self.notify_listeners()
        return True


async def async_setup_entry(hass: HomeAssistant, entry: GreeIrConfigEntry) -> None:
    """Set up Gree IR from a config entry."""
    configured_modes = tuple(
        HA_MODE_TO_LIB[HVACMode(mode)]
        for mode in entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
    )
    model = entry.data.get(CONF_MODEL, MODEL_GENERIC)
    entry.runtime_data = GreeIrRuntimeData(
        hass=hass,
        entry=entry,
        model=model,
        configured_modes=configured_modes,
        ac_state=GreeAcState(mode=configured_modes[0]),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GreeIrConfigEntry) -> None:
    """Unload a Gree IR config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
