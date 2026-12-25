"""Support for Atlantic Electrical Heater (With Adjustable Temperature Setpoint)."""

from typing import Any, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState

from homeassistant.components.climate import (
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature

from ..const import DOMAIN
from ..coordinator import OverkizDataUpdateCoordinator
from ..entity import OverkizEntity

PRESET_AUTO = "auto"
PRESET_COMFORT1 = "comfort-1"
PRESET_COMFORT2 = "comfort-2"
PRESET_FROST_PROTECTION = "frost_protection"
PRESET_PROG = "prog"
PRESET_EXTERNAL = "external"


# Map Overkiz presets to Home Assistant presets
OVERKIZ_TO_PRESET_MODE: dict[str, str] = {
    OverkizCommandParam.OFF: PRESET_NONE,
    OverkizCommandParam.FROSTPROTECTION: PRESET_FROST_PROTECTION,
    OverkizCommandParam.ECO: PRESET_ECO,
    OverkizCommandParam.COMFORT: PRESET_COMFORT,
    OverkizCommandParam.COMFORT_1: PRESET_COMFORT1,
    OverkizCommandParam.COMFORT_2: PRESET_COMFORT2,
    OverkizCommandParam.AUTO: PRESET_AUTO,
    OverkizCommandParam.BOOST: PRESET_BOOST,
    OverkizCommandParam.EXTERNAL: PRESET_EXTERNAL,
    OverkizCommandParam.INTERNAL: PRESET_PROG,
}

PRESET_MODE_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_PRESET_MODE.items()}

# Map Overkiz HVAC modes to Home Assistant HVAC modes
#
# HVAC_MODE_TO_OVERKIZ reverses this mapping, thus order matters.
# Multiple Overkiz states may map to the same Home Assistant HVAC mode,
# reversing the mapping picks the last one.
OVERKIZ_TO_HVAC_MODE: dict[str, HVACMode] = {
    OverkizCommandParam.ON: HVACMode.HEAT,
    OverkizCommandParam.MANUAL: HVACMode.HEAT,
    OverkizCommandParam.BASIC: HVACMode.HEAT,  # main command
    OverkizCommandParam.OFF: HVACMode.OFF,
    OverkizCommandParam.STANDBY: HVACMode.OFF,  # main command
    OverkizCommandParam.AUTO: HVACMode.AUTO,
    OverkizCommandParam.EXTERNAL: HVACMode.AUTO,
    OverkizCommandParam.PROG: HVACMode.AUTO,
    OverkizCommandParam.INTERNAL: HVACMode.AUTO,  # main command
}

OVERKIZ_TO_HVAC_ACTION: dict[str, HVACAction] = {
    OverkizCommandParam.STANDBY: HVACAction.IDLE,
    OverkizCommandParam.INCREASE: HVACAction.HEATING,
    OverkizCommandParam.NONE: HVACAction.OFF,
}

HVAC_MODE_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_HVAC_MODE.items()}

TEMPERATURE_SENSOR_DEVICE_INDEX = 2


class AtlanticElectricalHeaterWithAdjustableTemperatureSetpoint(
    OverkizEntity, ClimateEntity
):
    """Representation of Atlantic Electrical Heater.

    With Adjustable Temperature Setpoint.
    """

    _attr_hvac_modes = [*HVAC_MODE_TO_OVERKIZ]
    _attr_preset_modes = [*PRESET_MODE_TO_OVERKIZ]
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_translation_key = DOMAIN

    def __init__(
        self, device_url: str, coordinator: OverkizDataUpdateCoordinator
    ) -> None:
        """Init method."""
        super().__init__(device_url, coordinator)
        self.temperature_device = self.executor.linked_device(
            TEMPERATURE_SENSOR_DEVICE_INDEX
        )

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation ie. heat, cool mode."""
        states = self.device.states
        if (
            state := states.get(OverkizState.CORE_OPERATING_MODE)
        ) and state.value_as_str:
            return OVERKIZ_TO_HVAC_MODE[state.value_as_str]
        if (state := states.get(OverkizState.CORE_ON_OFF)) and state.value_as_str:
            return OVERKIZ_TO_HVAC_MODE[state.value_as_str]
        return HVACMode.OFF

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        await self.executor.async_execute_command(
            OverkizCommand.SET_OPERATING_MODE, HVAC_MODE_TO_OVERKIZ[hvac_mode]
        )

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return the current running hvac operation ie. heating, idle, off."""
        states = self.device.states

        # Percentage of nominal power in use; the most reliable heating
        # indicator, so prefer it when the device reports it.
        if (
            working_rate := states.get(OverkizState.IO_CURRENT_WORKING_RATE)
        ) and working_rate.value_as_float is not None:
            if self.hvac_mode == HVACMode.OFF:
                return HVACAction.OFF
            if working_rate.value_as_float > 0:
                return HVACAction.HEATING
            return HVACAction.IDLE

        # Fallback for devices without a working rate. Less accurate: some
        # devices keep reporting standby or none while heating.
        if (
            regulation_mode := states.get(OverkizState.CORE_REGULATION_MODE)
        ) and regulation_mode.value_as_str:
            return OVERKIZ_TO_HVAC_ACTION[regulation_mode.value_as_str]

        return HVACAction.OFF

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current preset mode, e.g., home, away, temp."""

        states = self.device.states

        if (
            state := states.get(OverkizState.IO_TARGET_HEATING_LEVEL)
        ) and state.value_as_str:
            return OVERKIZ_TO_PRESET_MODE[state.value_as_str]

        if (
            operating_mode := states.get(OverkizState.CORE_OPERATING_MODE)
        ) and operating_mode.value_as_str == OverkizCommandParam.EXTERNAL:
            return PRESET_EXTERNAL
        return None

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode."""

        if preset_mode == PRESET_EXTERNAL:
            command = OverkizCommand.SET_SCHEDULING_TYPE
        elif preset_mode in [PRESET_AUTO, PRESET_PROG]:
            command = OverkizCommand.SET_OPERATING_MODE
        else:
            command = OverkizCommand.SET_HEATING_LEVEL
        await self.executor.async_execute_command(
            command, PRESET_MODE_TO_OVERKIZ[preset_mode]
        )

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature."""
        # core:TargetTemperatureState stays pinned to comfort in auto mode.
        state_name = (
            OverkizState.IO_EFFECTIVE_TEMPERATURE_SETPOINT
            if self.hvac_mode == HVACMode.AUTO
            else OverkizState.CORE_TARGET_TEMPERATURE
        )
        if state := self.device.states.get(state_name):
            return state.value_as_float
        return None

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        if self.temperature_device is not None and (
            temperature := self.temperature_device.states.get(
                OverkizState.CORE_TEMPERATURE
            )
        ):
            return temperature.value_as_float
        return None

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new temperature."""
        temperature = kwargs[ClimateServiceArgument.TEMPERATURE]
        # setTargetTemperature would overwrite comfort instead of the preset.
        command = (
            OverkizCommand.SET_DEROGATED_TARGET_TEMPERATURE
            if self.hvac_mode == HVACMode.AUTO
            else OverkizCommand.SET_TARGET_TEMPERATURE
        )
        await self.executor.async_execute_command(command, temperature)
