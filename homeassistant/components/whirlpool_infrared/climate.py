"""Climate platform for the Whirlpool Infrared integration."""

from dataclasses import dataclass, replace
from typing import Any, Self, override

from infrared_protocols.commands.whirlpool_wlp import (
    MAX_TEMP,
    MIN_TEMP,
    WhirlpoolWlpCommand,
    WhirlpoolWlpFanSpeed,
    WhirlpoolWlpSwingV,
)

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    PRESET_BOOST,
    PRESET_ECO,
    PRESET_NONE,
    PRESET_SLEEP,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateExtraStoredData,
    ClimateServiceArgument,
    HVACMode,
    RestoreClimate,
)
from homeassistant.components.infrared import (
    InfraredEmitterConsumerEntity,
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolAcState, WhirlpoolIrConfigEntry
from .const import (
    CONF_HVAC_MODES,
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DEFAULT_HVAC_MODES,
    HA_MODE_TO_LIB,
    LIB_MODE_TO_HA,
)
from .entity import WhirlpoolIrEntity

PARALLEL_UPDATES = 1

_FAN_QUIET = "quiet"

_HA_FAN_TO_LIB: dict[str, tuple[WhirlpoolWlpFanSpeed, bool]] = {
    FAN_AUTO: (WhirlpoolWlpFanSpeed.AUTO, False),
    FAN_LOW: (WhirlpoolWlpFanSpeed.LOW, False),
    FAN_MEDIUM: (WhirlpoolWlpFanSpeed.MEDIUM, False),
    FAN_HIGH: (WhirlpoolWlpFanSpeed.HIGH, False),
    _FAN_QUIET: (WhirlpoolWlpFanSpeed.AUTO, True),
}

_PRESET_FLAGS: dict[str, tuple[bool, bool, bool]] = {
    PRESET_NONE: (False, False, False),
    PRESET_ECO: (True, False, False),
    PRESET_BOOST: (False, True, False),
    PRESET_SLEEP: (False, False, True),
}


def _fan_from_state(state: WhirlpoolAcState) -> str:
    """Return HA fan mode from shared WLP state."""
    if state.silent:
        return _FAN_QUIET
    for ha_fan, (lib_fan, _) in _HA_FAN_TO_LIB.items():
        if lib_fan == state.fan and ha_fan != _FAN_QUIET:
            return ha_fan
    return FAN_AUTO


def _preset_from_state(state: WhirlpoolAcState) -> str:
    """Return HA preset mode from shared WLP state."""
    if state.turbo:
        return PRESET_BOOST
    if state.sleep:
        return PRESET_SLEEP
    if state.eco:
        return PRESET_ECO
    return PRESET_NONE


def _hvac_mode_changes(hvac_mode: HVACMode) -> dict[str, Any]:
    """Return shared-state updates for an HVAC mode transition."""
    if hvac_mode is HVACMode.OFF:
        return {"power": False}
    return {"power": True, "mode": HA_MODE_TO_LIB[hvac_mode]}


@dataclass(kw_only=True)
class _WhirlpoolExtraStoredData(ClimateExtraStoredData):
    """Extra stored state keeping the last active operating mode."""

    last_active_hvac_mode: str

    @classmethod
    @override
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Restore extra stored data from a dict."""
        if (climate_data := ClimateExtraStoredData.from_dict(restored)) is None:
            return None
        if not isinstance(
            last_active_hvac_mode := restored.get("last_active_hvac_mode"), str
        ):
            return None
        return cls(
            **climate_data.as_dict(), last_active_hvac_mode=last_active_hvac_mode
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WhirlpoolIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Whirlpool IR climate entity from a config entry."""
    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            [
                WhirlpoolAcClimateWithReceiver(
                    entry, emitter_entity_id, receiver_entity_id
                )
            ]
        )
    else:
        async_add_entities([WhirlpoolAcClimateEntity(entry, emitter_entity_id)])


class WhirlpoolAcClimateEntity(
    WhirlpoolIrEntity, InfraredEmitterConsumerEntity, RestoreClimate
):
    """Whirlpool WLP AC climate entity controlled via an infrared emitter."""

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
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_fan_modes = [FAN_AUTO, FAN_LOW, FAN_MEDIUM, FAN_HIGH, _FAN_QUIET]
    _attr_swing_modes = [SWING_OFF, SWING_VERTICAL]
    _attr_preset_modes = [PRESET_NONE, PRESET_ECO, PRESET_BOOST, PRESET_SLEEP]

    def __init__(self, entry: WhirlpoolIrConfigEntry, emitter_entity_id: str) -> None:
        """Initialize Whirlpool AC climate entity."""
        super().__init__(entry)
        self._infrared_emitter_entity_id = emitter_entity_id

        configured_modes = entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
        self._attr_hvac_modes = [HVACMode.OFF] + [
            HVACMode(mode) for mode in configured_modes
        ]
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_target_temperature = 24.0
        self._attr_fan_mode = FAN_AUTO
        self._attr_swing_mode = SWING_OFF
        self._attr_preset_mode = PRESET_NONE

    @property
    def _last_active_hvac_mode(self) -> HVACMode:
        """Return the last active HVAC mode stored in shared state."""
        return LIB_MODE_TO_HA[self._runtime_data.ac_state.mode]

    @override
    async def async_added_to_hass(self) -> None:
        """Restore assumed state from the recorder."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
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
                self._attr_swing_mode = swing_mode
            if (
                preset_mode := last_state.attributes.get(
                    ClimateEntityStateAttribute.PRESET_MODE
                )
            ) in _PRESET_FLAGS:
                self._attr_preset_mode = preset_mode
            if (
                climate_data := await self.async_get_last_climate_data(
                    validate_range=True
                )
            ) is not None and (
                temperature := climate_data.native_target_temperature
            ) is not None:
                self._attr_native_target_temperature = float(round(temperature))

        last_active_hvac_mode = self._last_active_hvac_mode
        if (
            self._attr_hvac_mode is not None
            and self._attr_hvac_mode is not HVACMode.OFF
        ):
            last_active_hvac_mode = self._attr_hvac_mode
        elif (last_extra_data := await self.async_get_last_extra_data()) is not None:
            if (
                data := _WhirlpoolExtraStoredData.from_dict(last_extra_data.as_dict())
            ) is not None and (
                data.last_active_hvac_mode
                in (
                    mode.value
                    for mode in self._attr_hvac_modes
                    if mode is not HVACMode.OFF
                )
            ):
                last_active_hvac_mode = HVACMode(data.last_active_hvac_mode)

        fan, silent = _HA_FAN_TO_LIB[self._attr_fan_mode or FAN_AUTO]
        eco, turbo, sleep = _PRESET_FLAGS[self._attr_preset_mode or PRESET_NONE]
        swing_v = (
            WhirlpoolWlpSwingV.SWING
            if self._attr_swing_mode == SWING_VERTICAL
            else (
                WhirlpoolWlpSwingV.OFF
                if self._runtime_data.ac_state.swing_v == WhirlpoolWlpSwingV.SWING
                else self._runtime_data.ac_state.swing_v
            )
        )
        self._runtime_data.ac_state = replace(
            self._runtime_data.ac_state,
            power=self._attr_hvac_mode is not HVACMode.OFF,
            mode=HA_MODE_TO_LIB[last_active_hvac_mode],
            temperature=int(self._attr_native_target_temperature or 24),
            fan=fan,
            silent=silent,
            swing_v=swing_v,
            eco=eco,
            turbo=turbo,
            sleep=sleep,
        )
        self.async_on_remove(
            self._runtime_data.async_add_listener(self._sync_from_runtime)
        )

    @callback
    def _sync_from_runtime(self) -> None:
        """Keep climate attributes aligned with shared state updates."""
        state = self._runtime_data.ac_state
        new_swing = (
            SWING_VERTICAL if state.swing_v == WhirlpoolWlpSwingV.SWING else SWING_OFF
        )
        if self._attr_swing_mode != new_swing:
            self._attr_swing_mode = new_swing
            self.async_write_ha_state()

    @property
    @override
    def extra_restore_state_data(self) -> _WhirlpoolExtraStoredData:
        """Return extra data persisted alongside entity state."""
        return _WhirlpoolExtraStoredData(
            **super().extra_restore_state_data.as_dict(),
            last_active_hvac_mode=self._last_active_hvac_mode.value,
        )

    async def _async_apply_changes(self, *, send: bool, **changes: Any) -> None:
        """Apply updates to shared state, optionally sending the full IR frame."""
        async with self._runtime_data.send_lock:
            if send:
                await self._send_command(
                    replace(self._runtime_data.ac_state, **changes).to_command()
                )
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, **changes
            )
        self._runtime_data.async_notify_listeners()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode and transmit state."""
        await self._async_apply_changes(send=True, **_hvac_mode_changes(hvac_mode))
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    @override
    async def async_turn_on(self) -> None:
        """Turn the AC on using the last active operating mode."""
        await self.async_set_hvac_mode(self._last_active_hvac_mode)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set target temperature and optionally HVAC mode."""
        temp = round(kwargs[ClimateServiceArgument.TEMPERATURE])
        hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if hvac_mode is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)

        changes: dict[str, Any] = {"temperature": temp}
        if hvac_mode is not None:
            changes |= _hvac_mode_changes(hvac_mode)

        effective_mode = hvac_mode or self._attr_hvac_mode or HVACMode.OFF
        await self._async_apply_changes(
            send=effective_mode is not HVACMode.OFF or hvac_mode is HVACMode.OFF,
            **changes,
        )
        if hvac_mode is not None:
            self._attr_hvac_mode = hvac_mode
        self._attr_native_target_temperature = float(temp)
        self.async_write_ha_state()

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode (or quiet/silent)."""
        fan, silent = _HA_FAN_TO_LIB[fan_mode]
        await self._async_apply_changes(
            send=self._attr_hvac_mode not in (None, HVACMode.OFF),
            fan=fan,
            silent=silent,
        )
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set vertical swing mode."""
        swing_v = (
            WhirlpoolWlpSwingV.SWING
            if swing_mode == SWING_VERTICAL
            else WhirlpoolWlpSwingV.OFF
        )
        await self._async_apply_changes(
            send=self._attr_hvac_mode not in (None, HVACMode.OFF),
            swing_v=swing_v,
        )
        self._attr_swing_mode = swing_mode
        self.async_write_ha_state()

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set Eco, Boost (Turbo), Sleep, or None preset."""
        eco, turbo, sleep = _PRESET_FLAGS[preset_mode]
        await self._async_apply_changes(
            send=self._attr_hvac_mode not in (None, HVACMode.OFF),
            eco=eco,
            turbo=turbo,
            sleep=sleep,
        )
        self._attr_preset_mode = preset_mode
        self.async_write_ha_state()


class WhirlpoolAcClimateWithReceiver(
    WhirlpoolAcClimateEntity, InfraredReceiverConsumerEntity
):
    """Whirlpool AC climate entity with two-way receiver tracking."""

    def __init__(
        self,
        entry: WhirlpoolIrConfigEntry,
        emitter_entity_id: str,
        receiver_entity_id: str,
    ) -> None:
        """Initialize climate entity with a paired receiver."""
        super().__init__(entry, emitter_entity_id)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> None:
        """Sync state when a physical remote signal arrives."""
        command = WhirlpoolWlpCommand.from_raw_timings(signal.timings)
        if command is None or not self._runtime_data.apply_received_command(command):
            return

        state = self._runtime_data.ac_state
        self._attr_hvac_mode = (
            LIB_MODE_TO_HA[state.mode] if state.power else HVACMode.OFF
        )
        self._attr_native_target_temperature = float(state.temperature)
        self._attr_fan_mode = _fan_from_state(state)
        self._attr_swing_mode = (
            SWING_VERTICAL if state.swing_v == WhirlpoolWlpSwingV.SWING else SWING_OFF
        )
        self._attr_preset_mode = _preset_from_state(state)
        self.async_write_ha_state()
