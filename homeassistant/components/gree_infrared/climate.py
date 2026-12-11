"""Climate platform for Gree IR integration — Gree AC."""

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Self, override

from infrared_protocols.commands.gree_ac import (
    MAX_TEMP,
    MAX_TEMP_F,
    MIN_TEMP,
    MIN_TEMP_F,
    YAP1F_SWING_H_POSITIONS,
    YAP1F_SWING_POSITIONS,
    GreeAcFanSpeed,
    GreeAcFreshAir,
)

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_OFF,
    SWING_ON,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateExtraStoredData,
    ClimateServiceArgument,
    HVACMode,
    RestoreClimate,
)
from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import GreeAcState, GreeIrConfigEntry
from .const import (
    CONF_HVAC_MODES,
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DEFAULT_HVAC_MODES,
    ECONO_ALLOWED_MODES,
    HA_MODE_TO_LIB,
    LIB_MODE_TO_HA,
    SLEEP_BLOCKED_HVAC_MODES,
)
from .entity import GreeIrEmitterEntity

PARALLEL_UPDATES = 1

_HA_FAN_TO_LIB: dict[str, GreeAcFanSpeed] = {
    FAN_AUTO: GreeAcFanSpeed.AUTO,
    FAN_LOW: GreeAcFanSpeed.LOW,
    FAN_MEDIUM: GreeAcFanSpeed.MEDIUM,
    FAN_HIGH: GreeAcFanSpeed.HIGH,
}
_LIB_FAN_TO_HA: dict[GreeAcFanSpeed, str] = {v: k for k, v in _HA_FAN_TO_LIB.items()}

_ACTIVE_SWING_V_POSITIONS = (1, 7, 9, 11)
_ACTIVE_SWING_H_POSITIONS = (1, 13)


def _hvac_mode_changes(state: GreeAcState, hvac_mode: HVACMode) -> dict[str, Any]:
    """Return the frame fields an HVAC mode sets, including mode-gated resets."""
    if hvac_mode is HVACMode.OFF:
        changes: dict[str, Any] = {"power": False}
        if state.sleep:
            changes["sleep"] = False
        return changes
    lib_mode = HA_MODE_TO_LIB[hvac_mode]
    changes = {"power": True, "mode": lib_mode}
    if state.sleep and (
        not state.power
        or lib_mode != state.mode
        or hvac_mode in SLEEP_BLOCKED_HVAC_MODES
    ):
        changes["sleep"] = False
    if state.econo and lib_mode not in ECONO_ALLOWED_MODES:
        changes["econo"] = False
    return changes


@dataclass(kw_only=True)
class _GreeAcExtraStoredData(ClimateExtraStoredData):
    """Extra data restored alongside the entity's visible state."""

    last_active_hvac_mode: str
    sleep: bool = False
    anion: bool = False
    fresh_air: int = int(GreeAcFreshAir.OFF)
    timer_hours: float | None = None
    timer_deadline: str | None = None
    timer_device_deadline: str | None = None
    timer_expiry_power: bool | None = None
    is_fahrenheit: bool = False
    received_fahrenheit_temperature: int | None = None
    econo: bool = False
    display_temp: int = 2
    ifeel: bool = False
    swing_v_position: int | None = None
    swing_h_position: int = 0

    @classmethod
    @override
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize stored data from a dict."""
        if (climate_data := ClimateExtraStoredData.from_dict(restored)) is None:
            return None
        if not isinstance(
            last_active_hvac_mode := restored.get("last_active_hvac_mode"), str
        ):
            return None

        sleep = restored.get("sleep", False)
        anion = restored.get("anion", False)
        fresh_air = restored.get("fresh_air", int(GreeAcFreshAir.OFF))
        timer_hours = restored.get("timer_hours")
        timer_deadline = restored.get("timer_deadline")
        timer_device_deadline = restored.get("timer_device_deadline")
        timer_expiry_power = restored.get("timer_expiry_power")
        is_fahrenheit = restored.get("is_fahrenheit", False)
        received_f = restored.get("received_fahrenheit_temperature")
        econo = restored.get("econo", False)
        display_temp = restored.get("display_temp", 2)
        swing_v_position = restored.get("swing_v_position")
        swing_h_position = restored.get("swing_h_position", 0)
        ifeel = restored.get("ifeel", False)

        if not (
            isinstance(sleep, bool)
            and isinstance(anion, bool)
            and isinstance(fresh_air, int)
            and not isinstance(fresh_air, bool)
            and fresh_air in tuple(int(v) for v in GreeAcFreshAir)
            and (
                timer_hours is None
                or (
                    isinstance(timer_hours, (int, float))
                    and not isinstance(timer_hours, bool)
                    and 0.5 <= timer_hours <= 24
                    and (timer_hours * 2) % 1 == 0
                )
            )
            and (timer_deadline is None or isinstance(timer_deadline, str))
            and (
                timer_device_deadline is None or isinstance(timer_device_deadline, str)
            )
            and (timer_expiry_power is None or isinstance(timer_expiry_power, bool))
            and isinstance(is_fahrenheit, bool)
            and (
                received_f is None
                or (
                    isinstance(received_f, int)
                    and not isinstance(received_f, bool)
                    and received_f in range(MIN_TEMP_F, MAX_TEMP_F + 1)
                )
            )
            and isinstance(econo, bool)
            and isinstance(display_temp, int)
            and not isinstance(display_temp, bool)
            and display_temp in range(4)
            and isinstance(ifeel, bool)
            and (
                swing_v_position is None
                or (
                    isinstance(swing_v_position, int)
                    and not isinstance(swing_v_position, bool)
                    and swing_v_position in YAP1F_SWING_POSITIONS
                )
            )
            and isinstance(swing_h_position, int)
            and not isinstance(swing_h_position, bool)
            and swing_h_position in YAP1F_SWING_H_POSITIONS
        ):
            return None

        return cls(
            **climate_data.as_dict(),
            last_active_hvac_mode=last_active_hvac_mode,
            sleep=sleep,
            anion=anion,
            fresh_air=fresh_air,
            timer_hours=float(timer_hours) if timer_hours is not None else None,
            timer_deadline=timer_deadline,
            timer_device_deadline=timer_device_deadline,
            timer_expiry_power=timer_expiry_power,
            is_fahrenheit=is_fahrenheit,
            received_fahrenheit_temperature=received_f,
            econo=econo,
            display_temp=display_temp,
            ifeel=ifeel,
            swing_v_position=swing_v_position,
            swing_h_position=swing_h_position,
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Gree AC climate entity from config entry."""
    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            [GreeAcClimateWithReceiver(entry, emitter_entity_id, receiver_entity_id)]
        )
    else:
        async_add_entities([GreeAcClimateEntity(entry, emitter_entity_id)])


class GreeAcClimateEntity(GreeIrEmitterEntity, RestoreClimate):
    """Gree AC climate entity controlled via infrared emitter."""

    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1.0
    _attr_min_temp = float(MIN_TEMP)
    _attr_max_temp = float(MAX_TEMP)
    _attr_should_poll = False
    _attr_assumed_state = True
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.SWING_HORIZONTAL_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_fan_modes = [FAN_AUTO, FAN_LOW, FAN_MEDIUM, FAN_HIGH]
    _attr_swing_modes = [SWING_OFF, SWING_ON]
    _attr_swing_horizontal_modes = [SWING_OFF, SWING_ON]

    def __init__(self, entry: GreeIrConfigEntry, emitter_entity_id: str) -> None:
        """Initialize Gree AC climate entity."""
        super().__init__(entry)
        self._infrared_emitter_entity_id = emitter_entity_id

        configured_modes = entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
        self._attr_hvac_modes = [HVACMode.OFF] + [HVACMode(m) for m in configured_modes]
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_target_temperature = float(MIN_TEMP)
        self._attr_fan_mode = FAN_AUTO
        self._attr_swing_mode = SWING_OFF
        self._attr_swing_horizontal_mode = SWING_OFF

    @property
    def _last_active_hvac_mode(self) -> HVACMode:
        """Return the mode to send a power-off frame with."""
        return LIB_MODE_TO_HA[self._runtime_data.ac_state.mode]

    @callback
    def _sync_from_runtime_data(self) -> None:
        """Sync climate entity attributes from shared runtime ac_state."""
        state = self._runtime_data.ac_state
        self._attr_hvac_mode = (
            LIB_MODE_TO_HA[state.mode] if state.power else HVACMode.OFF
        )
        self._attr_fan_mode = _LIB_FAN_TO_HA[state.fan]
        self._attr_native_target_temperature = float(state.temperature)
        self._attr_swing_mode = SWING_ON if state.swing_v else SWING_OFF
        self._attr_swing_horizontal_mode = SWING_ON if state.swing_h else SWING_OFF
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed state, as infrared cannot read it back from the AC."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime_data.register_listener(self._sync_from_runtime_data)
        )
        self.async_on_remove(self._runtime_data.register_sender(self))

        last_state = await self.async_get_last_state()
        swing_v = self._runtime_data.ac_state.swing_v
        swing_h = self._runtime_data.ac_state.swing_h
        if last_state is not None and last_state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            if last_state.state in self._attr_hvac_modes:
                self._attr_hvac_mode = HVACMode(last_state.state)
            if (
                fan_mode := last_state.attributes.get(
                    ClimateEntityStateAttribute.FAN_MODE
                )
            ) in _HA_FAN_TO_LIB:
                self._attr_fan_mode = fan_mode
            if (
                swing_mode := last_state.attributes.get(
                    ClimateEntityStateAttribute.SWING_MODE
                )
            ) in self._attr_swing_modes:
                swing_v = swing_mode == SWING_ON
                self._attr_swing_mode = swing_mode
            if (
                swing_h_mode := last_state.attributes.get(
                    ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE
                )
            ) in self._attr_swing_horizontal_modes:
                swing_h = swing_h_mode == SWING_ON
                self._attr_swing_horizontal_mode = swing_h_mode
            if (
                climate_data := await self.async_get_last_climate_data(
                    validate_range=True
                )
            ) is not None and (
                temperature := climate_data.native_target_temperature
            ) is not None:
                self._attr_native_target_temperature = float(round(temperature))

        last_active_hvac_mode = self._last_active_hvac_mode
        current_mode = self._attr_hvac_mode
        if current_mode is not None and current_mode is not HVACMode.OFF:
            last_active_hvac_mode = current_mode

        restored_extra: _GreeAcExtraStoredData | None = None
        if (last_extra_data := await self.async_get_last_extra_data()) is not None:
            raw_extra = last_extra_data.as_dict()
            restored_extra = _GreeAcExtraStoredData.from_dict(raw_extra)
            restored_mode: str | None = (
                restored_extra.last_active_hvac_mode
                if restored_extra is not None
                else raw_extra.get("last_active_hvac_mode")
            )
            if (
                (current_mode is None or current_mode is HVACMode.OFF)
                and isinstance(restored_mode, str)
                and restored_mode
                in (
                    mode.value
                    for mode in self._attr_hvac_modes
                    if mode is not HVACMode.OFF
                )
            ):
                last_active_hvac_mode = HVACMode(restored_mode)

        state = replace(
            self._runtime_data.ac_state,
            power=self._attr_hvac_mode is not HVACMode.OFF,
            mode=HA_MODE_TO_LIB[last_active_hvac_mode],
            temperature=int(self._attr_native_target_temperature or MIN_TEMP),
            fan=_HA_FAN_TO_LIB[self._attr_fan_mode or FAN_AUTO],
            swing_v=swing_v,
            swing_h=swing_h,
        )

        if restored_extra is not None:
            timer_hours = restored_extra.timer_hours
            deadline = (
                (
                    dt_util.as_utc(parsed)
                    if (parsed := dt_util.parse_datetime(restored_extra.timer_deadline))
                    is not None
                    else None
                )
                if restored_extra.timer_deadline is not None
                else (
                    dt_util.utcnow() + timedelta(hours=timer_hours)
                    if timer_hours is not None
                    else None
                )
            )
            device_deadline = (
                dt_util.as_utc(parsed)
                if restored_extra.timer_device_deadline is not None
                and (
                    parsed := dt_util.parse_datetime(
                        restored_extra.timer_device_deadline
                    )
                )
                is not None
                else deadline
            )
            state = replace(
                state,
                sleep=(
                    False
                    if self._attr_hvac_mode in SLEEP_BLOCKED_HVAC_MODES
                    else restored_extra.sleep
                ),
                anion=restored_extra.anion,
                fresh_air=GreeAcFreshAir(restored_extra.fresh_air),
                timer_hours=timer_hours,
                is_fahrenheit=(
                    restored_extra.is_fahrenheit
                    if self._runtime_data.is_yap1f
                    else False
                ),
                received_fahrenheit_temperature=(
                    restored_extra.received_fahrenheit_temperature
                    if self._runtime_data.is_yap1f
                    else None
                ),
                econo=(
                    restored_extra.econo
                    if self._runtime_data.is_yap1f and state.mode in ECONO_ALLOWED_MODES
                    else False
                ),
                display_temp=(
                    restored_extra.display_temp if self._runtime_data.is_yap1f else 2
                ),
                ifeel=(restored_extra.ifeel if self._runtime_data.is_yap1f else False),
                swing_v_position=(
                    restored_extra.swing_v_position
                    if self._runtime_data.is_yap1f
                    else None
                ),
                swing_h_position=(
                    restored_extra.swing_h_position
                    if self._runtime_data.is_yap1f
                    else 0
                ),
            )
            self._runtime_data.timer_deadline = deadline
            self._runtime_data.timer_device_deadline = device_deadline
            self._runtime_data.timer_expiry_power = restored_extra.timer_expiry_power
            self._runtime_data.timer_restored = True
        elif self._attr_hvac_mode in SLEEP_BLOCKED_HVAC_MODES:
            state = replace(state, sleep=False)

        self._runtime_data.ac_state = state
        if (
            self._runtime_data.timer_device_deadline is not None
            or self._runtime_data.timer_deadline is not None
        ):
            if not self._runtime_data.reconcile_overdue_timer_locked():
                self._runtime_data.schedule_timer_expiry()
        self._runtime_data.update_ifeel_live()
        self._sync_from_runtime_data()
        self._runtime_data.notify_listeners()

    @property
    @override
    def extra_restore_state_data(self) -> _GreeAcExtraStoredData:
        """Return extra data to be restored alongside the entity's state."""
        state = self._runtime_data.ac_state
        return _GreeAcExtraStoredData(
            **super().extra_restore_state_data.as_dict(),
            last_active_hvac_mode=self._last_active_hvac_mode.value,
            sleep=state.sleep,
            anion=state.anion,
            fresh_air=int(state.fresh_air),
            timer_hours=state.timer_hours,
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
            is_fahrenheit=state.is_fahrenheit,
            received_fahrenheit_temperature=state.received_fahrenheit_temperature,
            econo=state.econo,
            display_temp=state.display_temp,
            ifeel=state.ifeel,
            swing_v_position=state.swing_v_position,
            swing_h_position=state.swing_h_position,
        )

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode."""
        await self._runtime_data.async_send_changes(
            self, lambda state: _hvac_mode_changes(state, hvac_mode)
        )

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on in the mode it was last active in."""
        await self.async_set_hvac_mode(self._last_active_hvac_mode)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, switching the HVAC mode when one is given."""
        temp = round(kwargs[ClimateServiceArgument.TEMPERATURE])
        hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if hvac_mode is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)

        def _changes(state: GreeAcState) -> dict[str, Any]:
            result: dict[str, Any] = {"temperature": temp}
            if hvac_mode is not None:
                result |= _hvac_mode_changes(state, hvac_mode)
            return result

        effective_mode = hvac_mode or self._attr_hvac_mode or HVACMode.OFF
        if effective_mode is not HVACMode.OFF or hvac_mode is HVACMode.OFF:
            await self._runtime_data.async_send_changes(
                self, _changes, clear_received_fahrenheit=True
            )
        else:
            await self._runtime_data.async_record_changes(
                {"temperature": temp}, clear_received_fahrenheit=True
            )

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        changes = {"fan": _HA_FAN_TO_LIB[fan_mode]}
        if self._attr_hvac_mode not in (None, HVACMode.OFF):
            await self._runtime_data.async_send_changes(self, changes)
        else:
            await self._runtime_data.async_record_changes(changes)

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set vertical swing mode."""
        self._valid_mode_or_raise("swing", swing_mode, self.swing_modes)
        swing_v = swing_mode == SWING_ON

        def _changes(state: GreeAcState) -> dict[str, Any]:
            result: dict[str, Any] = {"swing_v": swing_v}
            if self._runtime_data.is_yap1f and (
                (
                    swing_v
                    and state.swing_v_position not in (*_ACTIVE_SWING_V_POSITIONS, None)
                )
                or (not swing_v and state.swing_v_position in _ACTIVE_SWING_V_POSITIONS)
            ):
                result["swing_v_position"] = None
            return result

        if self._attr_hvac_mode not in (None, HVACMode.OFF):
            await self._runtime_data.async_send_changes(self, _changes)
        else:
            await self._runtime_data.async_record_changes(
                _changes(self._runtime_data.ac_state)
            )

    @override
    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Set horizontal swing mode."""
        self._valid_mode_or_raise(
            "horizontal_swing", swing_horizontal_mode, self.swing_horizontal_modes
        )
        swing_h = swing_horizontal_mode == SWING_ON

        def _changes(state: GreeAcState) -> dict[str, Any]:
            result: dict[str, Any] = {"swing_h": swing_h}
            if self._runtime_data.is_yap1f:
                if swing_h and state.swing_h_position not in _ACTIVE_SWING_H_POSITIONS:
                    result["swing_h_position"] = 1
                elif (
                    not swing_h and state.swing_h_position in _ACTIVE_SWING_H_POSITIONS
                ):
                    result["swing_h_position"] = 0
            return result

        if self._attr_hvac_mode not in (None, HVACMode.OFF):
            await self._runtime_data.async_send_changes(self, _changes)
        else:
            await self._runtime_data.async_record_changes(
                _changes(self._runtime_data.ac_state)
            )


class GreeAcClimateWithReceiver(GreeAcClimateEntity, InfraredReceiverConsumerEntity):
    """Gree AC climate entity that also tracks a configured infrared receiver."""

    def __init__(
        self, entry: GreeIrConfigEntry, emitter_entity_id: str, receiver_entity_id: str
    ) -> None:
        """Initialize Gree AC climate entity with a receiver."""
        super().__init__(entry, emitter_entity_id)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update state from a physical remote signal."""
        return self._runtime_data.apply_received_signal(signal)
