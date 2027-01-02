"""Climate platform for Gree IR integration — Gree AC."""

from dataclasses import dataclass, replace
from typing import Any, Self, override

from infrared_protocols.commands.gree_ac import (
    MAX_TEMP,
    MAX_TEMP_F,
    MIN_TEMP,
    MIN_TEMP_F,
    GreeAcFanSpeed,
    GreeYap1fHorizontalSwing,
    GreeYap1fVerticalSwing,
)

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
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

from . import GreeIrConfigEntry, fahrenheit_to_celsius
from .const import (
    CONF_HVAC_MODES,
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DEFAULT_HVAC_MODES,
    HA_MODE_TO_LIB,
    LIB_MODE_TO_HA,
    MODEL_YAP1F,
)
from .entity import GreeIrEntity

PARALLEL_UPDATES = 1

_HA_FAN_TO_LIB: dict[str, GreeAcFanSpeed] = {
    FAN_AUTO: GreeAcFanSpeed.AUTO,
    FAN_LOW: GreeAcFanSpeed.LOW,
    FAN_MEDIUM: GreeAcFanSpeed.MEDIUM,
    FAN_HIGH: GreeAcFanSpeed.HIGH,
}
_LIB_FAN_TO_HA: dict[GreeAcFanSpeed, str] = {v: k for k, v in _HA_FAN_TO_LIB.items()}


def _hvac_mode_changes(hvac_mode: HVACMode) -> dict[str, Any]:
    """Return the frame fields an HVAC mode sets; off keeps the mode last active."""
    if hvac_mode is HVACMode.OFF:
        return {"power": False}
    return {"power": True, "mode": HA_MODE_TO_LIB[hvac_mode]}


_VALID_V_SWING_VALUES = tuple(int(v) for v in GreeYap1fVerticalSwing)
_VALID_H_SWING_VALUES = tuple(int(v) for v in GreeYap1fHorizontalSwing)


@dataclass(kw_only=True)
class _GreeAcExtraStoredData(ClimateExtraStoredData):
    """Extra data restored alongside the entity's visible state.

    Holds the mode the unit was last actively in plus received swing/vane and
    Fahrenheit setpoint metadata needed to re-emit faithful frames after reload.
    """

    last_active_hvac_mode: str
    swing_v: bool = False
    swing_h: bool = False
    swing_v_position: int | None = None
    swing_h_position: int | None = None
    received_fahrenheit_temperature: int | None = None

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

        swing_v = restored.get("swing_v", False)
        swing_h = restored.get("swing_h", False)
        swing_v_position = restored.get("swing_v_position")
        swing_h_position = restored.get("swing_h_position")
        received_f = restored.get("received_fahrenheit_temperature")
        if not (
            isinstance(swing_v, bool)
            and isinstance(swing_h, bool)
            and (
                swing_v_position is None
                or (
                    isinstance(swing_v_position, int)
                    and not isinstance(swing_v_position, bool)
                    and swing_v_position in _VALID_V_SWING_VALUES
                )
            )
            and (
                swing_h_position is None
                or (
                    isinstance(swing_h_position, int)
                    and not isinstance(swing_h_position, bool)
                    and swing_h_position in _VALID_H_SWING_VALUES
                )
            )
            and (
                received_f is None
                or (
                    isinstance(received_f, int)
                    and not isinstance(received_f, bool)
                    and received_f in range(MIN_TEMP_F, MAX_TEMP_F + 1)
                )
            )
        ):
            return None

        return cls(
            **climate_data.as_dict(),
            last_active_hvac_mode=last_active_hvac_mode,
            swing_v=swing_v,
            swing_h=swing_h,
            swing_v_position=swing_v_position,
            swing_h_position=swing_h_position,
            received_fahrenheit_temperature=received_f,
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


class GreeAcClimateEntity(GreeIrEntity, InfraredEmitterConsumerEntity, RestoreClimate):
    """Gree AC climate entity controlled via infrared emitter."""

    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1.0
    _attr_min_temp = float(MIN_TEMP)
    _attr_max_temp = float(MAX_TEMP)
    _attr_should_poll = False
    _attr_assumed_state = True
    # Every mode's frame carries a temperature and a fan field, so target temperature
    # and fan mode are always supported regardless of which modes are configured.
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_fan_modes = [FAN_AUTO, FAN_LOW, FAN_MEDIUM, FAN_HIGH]

    def __init__(self, entry: GreeIrConfigEntry, emitter_entity_id: str) -> None:
        """Initialize Gree AC climate entity."""
        super().__init__(entry)
        self._infrared_emitter_entity_id = emitter_entity_id

        configured_modes = entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
        self._attr_hvac_modes = [HVACMode.OFF] + [HVACMode(m) for m in configured_modes]
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_target_temperature = float(MIN_TEMP)
        self._attr_fan_mode = FAN_AUTO

    @property
    def _last_active_hvac_mode(self) -> HVACMode:
        """Return the mode to send a power-off frame with.

        Those frames still carry a mode field, since the protocol has no dedicated
        OFF mode, so the shared state keeps the last active one while the unit is
        off.
        """
        return LIB_MODE_TO_HA[self._runtime_data.ac_state.mode]

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed state, as infrared cannot read it back from the AC."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        restored_target_temp = False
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
                climate_data := await self.async_get_last_climate_data(
                    validate_range=True
                )
            ) is not None and (
                temperature := climate_data.native_target_temperature
            ) is not None:
                self._attr_native_target_temperature = float(round(temperature))
                restored_target_temp = True

        last_active_hvac_mode = self._last_active_hvac_mode
        current_mode = self._attr_hvac_mode
        if current_mode is not None and current_mode is not HVACMode.OFF:
            last_active_hvac_mode = current_mode

        restored_extra: _GreeAcExtraStoredData | None = None
        if (last_extra_data := await self.async_get_last_extra_data()) is not None:
            restored = last_extra_data.as_dict()
            restored_extra = _GreeAcExtraStoredData.from_dict(restored)
            if current_mode is None or current_mode is HVACMode.OFF:
                restored_mode: str | None
                if restored_extra is not None:
                    restored_mode = restored_extra.last_active_hvac_mode
                else:
                    # Saved before 2026.11 without the temperatures, remove in 2027.5
                    restored_mode = restored.get("last_active_hvac_mode")
                if isinstance(restored_mode, str) and restored_mode in (
                    mode.value
                    for mode in self._attr_hvac_modes
                    if mode is not HVACMode.OFF
                ):
                    last_active_hvac_mode = HVACMode(restored_mode)

        extra_updates: dict[str, Any] = {}
        if restored_extra is not None:
            extra_updates["swing_v"] = restored_extra.swing_v
            extra_updates["swing_h"] = restored_extra.swing_h
            if self._runtime_data.model == MODEL_YAP1F:
                extra_updates["swing_v_position"] = (
                    GreeYap1fVerticalSwing(restored_extra.swing_v_position)
                    if restored_extra.swing_v_position is not None
                    else None
                )
                extra_updates["swing_h_position"] = (
                    GreeYap1fHorizontalSwing(restored_extra.swing_h_position)
                    if restored_extra.swing_h_position is not None
                    else None
                )
                if (
                    received_f := restored_extra.received_fahrenheit_temperature
                ) is not None:
                    if (
                        not restored_target_temp
                        and (
                            climate_data := await self.async_get_last_climate_data(
                                validate_range=True
                            )
                        )
                        is not None
                        and (temperature := climate_data.native_target_temperature)
                        is not None
                    ):
                        self._attr_native_target_temperature = float(round(temperature))
                        restored_target_temp = True
                    if restored_target_temp and fahrenheit_to_celsius(
                        received_f
                    ) == int(self._attr_native_target_temperature or MIN_TEMP):
                        extra_updates["received_fahrenheit_temperature"] = received_f

        state = replace(
            self._runtime_data.ac_state,
            power=self._attr_hvac_mode is not HVACMode.OFF,
            mode=HA_MODE_TO_LIB[last_active_hvac_mode],
            temperature=int(self._attr_native_target_temperature or MIN_TEMP),
            fan=_HA_FAN_TO_LIB[self._attr_fan_mode or FAN_AUTO],
            **extra_updates,
        )
        if self._runtime_data.model == MODEL_YAP1F:
            try:
                state.to_command(MODEL_YAP1F)
            except ValueError:
                state = replace(
                    state,
                    swing_v=False,
                    swing_h=False,
                    swing_v_position=None,
                    swing_h_position=None,
                )

        self._runtime_data.ac_state = state

    @property
    @override
    def extra_restore_state_data(self) -> _GreeAcExtraStoredData:
        """Return extra data to be restored alongside the entity's state."""
        state = self._runtime_data.ac_state
        return _GreeAcExtraStoredData(
            **super().extra_restore_state_data.as_dict(),
            last_active_hvac_mode=self._last_active_hvac_mode.value,
            swing_v=state.swing_v,
            swing_h=state.swing_h,
            swing_v_position=(
                int(state.swing_v_position)
                if state.swing_v_position is not None
                else None
            ),
            swing_h_position=(
                int(state.swing_h_position)
                if state.swing_h_position is not None
                else None
            ),
            received_fahrenheit_temperature=state.received_fahrenheit_temperature,
        )

    async def _async_send_changes(self, **changes: Any) -> None:
        """Send a frame applying the given fields to the shared state."""
        async with self._runtime_data.send_lock:
            await self._send_command(
                replace(self._runtime_data.ac_state, **changes).to_command(
                    self._runtime_data.model
                )
            )
            # Only the fields asked for are written back: a frame from the remote
            # may have landed while this one was going out, and the rest of what it
            # carries is not this call's to undo.
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, **changes
            )

    async def _async_record_changes(self, **changes: Any) -> None:
        """Record fields changed while the unit is off, without sending a frame.

        The shared state is the latest known state of the unit, so it has to hold
        what this entity shows even when no frame goes out.
        """
        async with self._runtime_data.send_lock:
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, **changes
            )

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode."""
        await self._async_send_changes(**_hvac_mode_changes(hvac_mode))
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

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

        changes: dict[str, Any] = {
            "temperature": temp,
            "received_fahrenheit_temperature": None,
        }
        if hvac_mode is not None:
            changes |= _hvac_mode_changes(hvac_mode)

        effective_mode = hvac_mode or self._attr_hvac_mode or HVACMode.OFF
        # A temperature change on its own has nothing to send while the unit is off.
        if effective_mode is not HVACMode.OFF or hvac_mode is HVACMode.OFF:
            await self._async_send_changes(**changes)
        else:
            await self._async_record_changes(**changes)

        if hvac_mode is not None:
            self._attr_hvac_mode = hvac_mode

        self._attr_native_target_temperature = float(temp)
        self.async_write_ha_state()

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        hvac_mode = self._attr_hvac_mode
        if hvac_mode is not None and hvac_mode is not HVACMode.OFF:
            await self._async_send_changes(fan=_HA_FAN_TO_LIB[fan_mode])
        else:
            await self._async_record_changes(fan=_HA_FAN_TO_LIB[fan_mode])
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()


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
        command = self._runtime_data.decode_timings(signal.timings)
        if command is None:
            return False
        if not self._runtime_data.apply_received_command(command):
            return True

        state = self._runtime_data.ac_state
        self._attr_hvac_mode = (
            LIB_MODE_TO_HA[state.mode] if state.power else HVACMode.OFF
        )
        self._attr_fan_mode = _LIB_FAN_TO_HA[state.fan]
        self._attr_native_target_temperature = float(state.temperature)
        self.async_write_ha_state()
        return True
