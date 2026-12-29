"""Climate platform for LG IR integration — LG AC."""

from dataclasses import dataclass
import math
from typing import Any, Self, override

from infrared_protocols.codes.lg.ac import LGACCode
from infrared_protocols.commands.lg_ac import (
    MAX_TEMP,
    MIN_TEMP,
    LgAcCommand,
    LgAcFanSpeed,
    LgAcFixedCommand,
    LgAcMode,
)

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_OFF,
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
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_DEVICE_TYPE,
    CONF_HVAC_MODES,
    CONF_INFRARED_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    CONF_TEMPERATURE_SENSOR,
    LGDeviceType,
)
from .entity import LgIrEntity

PARALLEL_UPDATES = 1

FAN_QUIET = "quiet"
FAN_MEDIUM_LOW = "medium_low"
FAN_MEDIUM_HIGH = "medium_high"

_HA_FAN_TO_LIB: dict[str, LgAcFanSpeed] = {
    FAN_AUTO: LgAcFanSpeed.AUTO,
    FAN_QUIET: LgAcFanSpeed.QUIET,
    FAN_LOW: LgAcFanSpeed.LOW,
    FAN_MEDIUM_LOW: LgAcFanSpeed.MEDIUM_LOW,
    FAN_MEDIUM: LgAcFanSpeed.MEDIUM,
    FAN_MEDIUM_HIGH: LgAcFanSpeed.MEDIUM_HIGH,
    FAN_HIGH: LgAcFanSpeed.HIGH,
}
_LIB_FAN_TO_HA: dict[LgAcFanSpeed, str] = {v: k for k, v in _HA_FAN_TO_LIB.items()}

_HA_MODE_TO_LIB: dict[HVACMode, LgAcMode] = {
    HVACMode.OFF: LgAcMode.OFF,
    HVACMode.COOL: LgAcMode.COOL,
    HVACMode.HEAT: LgAcMode.HEAT,
    HVACMode.DRY: LgAcMode.DRY,
    HVACMode.FAN_ONLY: LgAcMode.FAN_ONLY,
}
_LIB_MODE_TO_HA: dict[LgAcMode, HVACMode] = {v: k for k, v in _HA_MODE_TO_LIB.items()}

# Only these modes carry a temperature in the LG AC protocol frame.
_TEMPERATURE_MODES = (LgAcMode.COOL, LgAcMode.HEAT)

SWING_LOWEST = "lowest"
SWING_LOW = "low"
SWING_MIDDLE_LOW = "middle_low"
SWING_MIDDLE_HIGH = "middle_high"
SWING_HIGH = "high"
SWING_HIGHEST = "highest"
SWING_OSCILLATE = "swing"

SWING_LEFT = "left"
SWING_MIDDLE_LEFT = "middle_left"
SWING_MIDDLE = "middle"
SWING_MIDDLE_RIGHT = "middle_right"
SWING_RIGHT = "right"

# Oscillates in one half
SWING_LEFT_HALF = "left_half"
SWING_RIGHT_HALF = "right_half"

# The six vane positions plus off and the oscillating "swing" mode share the vertical
# swing dropdown. There is no true centre position on this ladder.
_HA_SWING_TO_LIB: dict[str, LGACCode] = {
    SWING_OFF: LGACCode.SWING_V_OFF,
    SWING_HIGHEST: LGACCode.SWING_V_HIGHEST,
    SWING_HIGH: LGACCode.SWING_V_HIGH,
    SWING_MIDDLE_HIGH: LGACCode.SWING_V_MIDDLE_HIGH,
    SWING_MIDDLE_LOW: LGACCode.SWING_V_MIDDLE_LOW,
    SWING_LOW: LGACCode.SWING_V_LOW,
    SWING_LOWEST: LGACCode.SWING_V_LOWEST,
    SWING_OSCILLATE: LGACCode.SWING_V_SWING,
}
_LIB_SWING_TO_HA: dict[LGACCode, str] = {v: k for k, v in _HA_SWING_TO_LIB.items()}

_HA_SWING_H_TO_LIB: dict[str, LGACCode] = {
    SWING_OFF: LGACCode.SWING_H_OFF,
    SWING_LEFT: LGACCode.SWING_H_LEFT,
    SWING_MIDDLE_LEFT: LGACCode.SWING_H_MIDDLE_LEFT,
    SWING_MIDDLE: LGACCode.SWING_H_MIDDLE,
    SWING_MIDDLE_RIGHT: LGACCode.SWING_H_MIDDLE_RIGHT,
    SWING_RIGHT: LGACCode.SWING_H_RIGHT,
    SWING_LEFT_HALF: LGACCode.SWING_H_MIDDLE_TO_LEFT,
    SWING_RIGHT_HALF: LGACCode.SWING_H_MIDDLE_TO_RIGHT,
    SWING_OSCILLATE: LGACCode.SWING_H_SWING,
}
_LIB_SWING_H_TO_HA: dict[LGACCode, str] = {v: k for k, v in _HA_SWING_H_TO_LIB.items()}


@dataclass(kw_only=True)
class _LgAcExtraStoredData(ClimateExtraStoredData):
    """Extra data restored alongside the entity's visible state.

    Holds the mode to turn back on in, which the visible state no longer records
    once the unit is off.
    """

    last_on_hvac_mode: str

    @classmethod
    @override
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize stored data from a dict."""
        if (climate_data := ClimateExtraStoredData.from_dict(restored)) is None:
            return None
        if not isinstance(last_on_hvac_mode := restored.get("last_on_hvac_mode"), str):
            return None
        return cls(**climate_data.as_dict(), last_on_hvac_mode=last_on_hvac_mode)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LG AC climate entity from config entry."""
    if entry.data[CONF_DEVICE_TYPE] != LGDeviceType.AC:
        return

    emitter_entity_id = entry.data[CONF_INFRARED_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            [LgAcClimateWithReceiver(entry, emitter_entity_id, receiver_entity_id)]
        )
    else:
        async_add_entities([LgAcClimateEntity(entry, emitter_entity_id)])


class LgAcClimateEntity(LgIrEntity, InfraredEmitterConsumerEntity, RestoreClimate):
    """LG AC climate entity controlled via infrared emitter."""

    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1.0
    _attr_min_temp = float(MIN_TEMP)
    _attr_max_temp = float(MAX_TEMP)
    _attr_should_poll = False
    _attr_assumed_state = True
    _attr_translation_key = "lg_ac"
    _attr_fan_modes = [
        FAN_AUTO,
        FAN_QUIET,
        FAN_LOW,
        FAN_MEDIUM_LOW,
        FAN_MEDIUM,
        FAN_MEDIUM_HIGH,
        FAN_HIGH,
    ]
    _attr_swing_modes = list(_HA_SWING_TO_LIB)
    _attr_swing_horizontal_modes = list(_HA_SWING_H_TO_LIB)

    def __init__(self, entry: ConfigEntry, emitter_entity_id: str) -> None:
        """Initialize LG AC climate entity."""
        super().__init__(entry, unique_id_suffix="climate", device_name="LG AC")
        self._infrared_emitter_entity_id = emitter_entity_id
        self._temperature_sensor = entry.data.get(CONF_TEMPERATURE_SENSOR)
        self._attr_native_current_temperature = None

        configured_modes = entry.data.get(
            CONF_HVAC_MODES, [HVACMode.COOL, HVACMode.DRY]
        )
        self._attr_hvac_modes = [HVACMode.OFF] + [HVACMode(m) for m in configured_modes]
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_target_temperature = float(MIN_TEMP)
        self._attr_fan_mode = FAN_AUTO
        self._attr_swing_mode = SWING_OFF
        self._attr_swing_horizontal_mode = SWING_OFF
        self._last_on_hvac_mode = self._attr_hvac_modes[1]

        self._attr_supported_features = (
            ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.SWING_HORIZONTAL_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        # Without a temperature-carrying mode no target temperature can ever be sent.
        if any(
            _HA_MODE_TO_LIB[mode] in _TEMPERATURE_MODES
            for mode in self._attr_hvac_modes
        ):
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed state, as infrared cannot read it back from the AC."""
        await super().async_added_to_hass()

        if self._temperature_sensor:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self._temperature_sensor],
                    self._async_temperature_changed,
                )
            )
            self._update_external_temperature(
                self.hass.states.get(self._temperature_sensor)
            )

        last_extra_data = await self.async_get_last_extra_data()
        if (
            last_extra_data is not None
            and (data := _LgAcExtraStoredData.from_dict(last_extra_data.as_dict()))
            is not None
            and data.last_on_hvac_mode in self._attr_hvac_modes
            and data.last_on_hvac_mode != HVACMode.OFF
        ):
            self._last_on_hvac_mode = HVACMode(data.last_on_hvac_mode)

        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            return

        if last_state.state in self._attr_hvac_modes:
            self._attr_hvac_mode = HVACMode(last_state.state)
            if self._attr_hvac_mode is not HVACMode.OFF:
                self._last_on_hvac_mode = self._attr_hvac_mode
        if (
            fan_mode := last_state.attributes.get(ClimateEntityStateAttribute.FAN_MODE)
        ) in _HA_FAN_TO_LIB:
            self._attr_fan_mode = fan_mode
        if (
            climate_data := await self.async_get_last_climate_data(validate_range=True)
        ) is not None and (
            temperature := climate_data.native_target_temperature
        ) is not None:
            self._attr_native_target_temperature = float(round(temperature))
        if (
            swing := last_state.attributes.get(ClimateEntityStateAttribute.SWING_MODE)
        ) in _HA_SWING_TO_LIB:
            self._attr_swing_mode = swing
        if (
            swing_h := last_state.attributes.get(
                ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE
            )
        ) in _HA_SWING_H_TO_LIB:
            self._attr_swing_horizontal_mode = swing_h

    @callback
    def _async_temperature_changed(self, event: Event[EventStateChangedData]) -> None:
        """Publish sensor changes without transmitting any IR commands."""
        self._update_external_temperature(event.data["new_state"])
        self.async_write_ha_state()

    @callback
    def _update_external_temperature(self, state: State | None) -> None:
        """Read a finite sensor value in the climate's native Celsius unit."""
        self._attr_native_current_temperature = None
        if state is None:
            return
        try:
            value = float(state.state)
            unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            if not math.isfinite(value) or unit not in TemperatureConverter.VALID_UNITS:
                return
            self._attr_native_current_temperature = TemperatureConverter.convert(
                value, unit, UnitOfTemperature.CELSIUS
            )
        except TypeError, ValueError:
            return

    @property
    @override
    def extra_restore_state_data(self) -> _LgAcExtraStoredData:
        """Return extra data to be restored alongside the entity's state."""
        return _LgAcExtraStoredData(
            **super().extra_restore_state_data.as_dict(),
            last_on_hvac_mode=self._last_on_hvac_mode.value,
        )

    @callback
    def _set_hvac_mode_state(self, hvac_mode: HVACMode) -> None:
        """Record the HVAC mode the unit is now in."""
        self._attr_hvac_mode = hvac_mode
        if hvac_mode is not HVACMode.OFF:
            self._last_on_hvac_mode = hvac_mode

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode."""
        temp = int(self._attr_native_target_temperature or MIN_TEMP)
        await self._send_command(
            self._build_command(
                _HA_MODE_TO_LIB[hvac_mode], temp, self._attr_fan_mode or FAN_AUTO
            )
        )
        self._set_hvac_mode_state(hvac_mode)
        self.async_write_ha_state()

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on in the mode it was last on in."""
        await self.async_set_hvac_mode(self._last_on_hvac_mode)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, switching the HVAC mode when one is given."""
        temp = round(kwargs[ClimateServiceArgument.TEMPERATURE])
        hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if hvac_mode is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)

        lib_mode = _HA_MODE_TO_LIB.get(
            hvac_mode or self._attr_hvac_mode or HVACMode.OFF, LgAcMode.OFF
        )
        if hvac_mode is not None or lib_mode in _TEMPERATURE_MODES:
            await self._send_command(
                self._build_command(lib_mode, temp, self._attr_fan_mode or FAN_AUTO)
            )
            if hvac_mode is not None:
                self._set_hvac_mode_state(hvac_mode)

        self._attr_native_target_temperature = float(temp)
        self.async_write_ha_state()

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        lib_mode = _HA_MODE_TO_LIB.get(
            self._attr_hvac_mode or HVACMode.OFF, LgAcMode.OFF
        )
        if lib_mode is not LgAcMode.OFF:
            temp = int(self._attr_native_target_temperature or MIN_TEMP)
            await self._send_command(self._build_command(lib_mode, temp, fan_mode))
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set the vertical swing mode.

        Each vane position is a self-contained fixed code, so it is sent directly
        rather than folded into the current state frame.
        """
        await self._send_command(_HA_SWING_TO_LIB[swing_mode].to_command())
        self._attr_swing_mode = swing_mode
        self.async_write_ha_state()

    @override
    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Set the horizontal swing mode."""
        await self._send_command(_HA_SWING_H_TO_LIB[swing_horizontal_mode].to_command())
        self._attr_swing_horizontal_mode = swing_horizontal_mode
        self.async_write_ha_state()

    def _build_command(self, mode: LgAcMode, temp: int, fan_mode: str) -> LgAcCommand:
        """Build a command from a mode, a temperature and a fan mode.

        The library drops the temperature for the modes whose frames cannot carry one,
        so it can be passed unconditionally.
        """
        return LgAcCommand(mode=mode, temperature=temp, fan=_HA_FAN_TO_LIB[fan_mode])


class LgAcClimateWithReceiver(LgAcClimateEntity, InfraredReceiverConsumerEntity):
    """LG AC climate entity that also tracks a configured infrared receiver."""

    def __init__(
        self, entry: ConfigEntry, emitter_entity_id: str, receiver_entity_id: str
    ) -> None:
        """Initialize LG AC climate entity with a receiver."""
        super().__init__(entry, emitter_entity_id)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update state from a physical remote signal."""
        command = LgAcCommand.from_raw_timings(signal.timings)
        if command is None:
            return self._handle_fixed_signal(signal)

        hvac_mode = _LIB_MODE_TO_HA[command.mode]
        if hvac_mode not in self._attr_hvac_modes:
            return True
        self._set_hvac_mode_state(hvac_mode)

        # Power-off frames omit fan and temperature, so preserve the last known values.
        if command.fan is not None:
            self._attr_fan_mode = _LIB_FAN_TO_HA[command.fan]
        if command.temperature is not None:
            self._attr_native_target_temperature = float(command.temperature)

        self.async_write_ha_state()
        return True

    @callback
    def _handle_fixed_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update the swing state from a fixed-code frame (e.g. a vane button).

        Return True if the frame is a known LG AC code.
        """
        command = LgAcFixedCommand.from_raw_timings(signal.timings)
        if command is None:
            return False
        try:
            code = LGACCode(command.code)
        except ValueError:
            return False

        if (swing := _LIB_SWING_TO_HA.get(code)) is not None:
            self._attr_swing_mode = swing
            self.async_write_ha_state()
        elif (swing_h := _LIB_SWING_H_TO_HA.get(code)) is not None:
            self._attr_swing_horizontal_mode = swing_h
            self.async_write_ha_state()
        return True
