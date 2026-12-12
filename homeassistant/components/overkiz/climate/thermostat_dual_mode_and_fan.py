"""Support for ThermostatDualModeAndFan (e.g. Atlantic/Fujitsu air conditioners)."""

from typing import Any, cast, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState
from pyoverkiz.models import Command

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature

from ..const import DOMAIN
from ..coordinator import OverkizDataUpdateCoordinator
from ..entity import OverkizEntity

# Setpoints are floats, 7.0-35.0 °C (DualThermostat profile in pyoverkiz).
TEMP_MIN = 7.0
TEMP_MAX = 35.0

OVERKIZ_TO_HVAC_MODES: dict[str, HVACMode] = {
    OverkizCommandParam.OFF: HVACMode.OFF,
    OverkizCommandParam.AUTO: HVACMode.AUTO,
    OverkizCommandParam.COOL: HVACMode.COOL,
    OverkizCommandParam.HEAT: HVACMode.HEAT,
    OverkizCommandParam.FAN_ONLY: HVACMode.FAN_ONLY,
    OverkizCommandParam.DRY: HVACMode.DRY,
}

HVAC_MODES_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_HVAC_MODES.items()}

OVERKIZ_TO_FAN_MODES: dict[str, str] = {
    OverkizCommandParam.AUTO: FAN_AUTO,
    OverkizCommandParam.LOW: FAN_LOW,
    OverkizCommandParam.MEDIUM: FAN_MEDIUM,
    OverkizCommandParam.HIGH: FAN_HIGH,
    OverkizCommandParam.SILENT: "silent",
}

FAN_MODES_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_FAN_MODES.items()}


class ThermostatDualModeAndFan(OverkizEntity, ClimateEntity):
    """Representation of a ThermostatDualModeAndFan device."""

    _attr_hvac_modes = [*HVAC_MODES_TO_OVERKIZ]
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_translation_key = DOMAIN
    _attr_min_temp = TEMP_MIN
    _attr_max_temp = TEMP_MAX
    _attr_target_temperature_step = 0.5

    def __init__(
        self, device_url: str, coordinator: OverkizDataUpdateCoordinator
    ) -> None:
        """Init method."""
        super().__init__(device_url, coordinator)

        if self.device.states.get(OverkizState.ZIGBEE_FAN_SPEED_MODE):
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE
            self._attr_fan_modes = [*FAN_MODES_TO_OVERKIZ]

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation ie. heat, cool mode."""
        if (
            mode := self.device.states.get_value(OverkizState.ZIGBEE_THERMOSTAT_MODE)
        ) is not None:
            return OVERKIZ_TO_HVAC_MODES.get(cast(str, mode), HVACMode.OFF)

        return HVACMode.OFF

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        await self.executor.async_execute_command(
            OverkizCommand.SET_THERMOSTAT_MODE, HVAC_MODES_TO_OVERKIZ[hvac_mode]
        )

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        if (
            mode := self.device.states.get_value(OverkizState.ZIGBEE_FAN_SPEED_MODE)
        ) is not None:
            return OVERKIZ_TO_FAN_MODES.get(cast(str, mode))

        return None

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        await self.executor.async_execute_command(
            OverkizCommand.SET_FAN_MODE, FAN_MODES_TO_OVERKIZ[fan_mode]
        )

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return current temperature."""
        if (
            temperature := self.device.states.get(OverkizState.CORE_TEMPERATURE)
        ) is not None:
            return cast(float, temperature.value)

        return None

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        # The device keeps separate heating and cooling setpoints; expose the
        # one matching the active mode (heating setpoint in AUTO/OFF/HEAT/
        # FAN_ONLY, cooling setpoint in COOL/DRY).
        if self.hvac_mode in (HVACMode.COOL, HVACMode.DRY):
            state = OverkizState.CORE_COOLING_TARGET_TEMPERATURE
        else:
            state = OverkizState.CORE_HEATING_TARGET_TEMPERATURE

        if (temperature := self.device.states.get(state)) is not None:
            return cast(float, temperature.value)

        return None

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new temperature."""
        temperature = kwargs[ClimateServiceArgument.TEMPERATURE]

        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            if hvac_mode not in HVAC_MODES_TO_OVERKIZ:
                raise ValueError(f"Unsupported HVAC mode: {hvac_mode}")
        else:
            hvac_mode = self.hvac_mode

        if hvac_mode in (HVACMode.COOL, HVACMode.DRY):
            command = OverkizCommand.SET_COOLING_TARGET_TEMPERATURE
        else:
            command = OverkizCommand.SET_HEATING_TARGET_TEMPERATURE

        if ClimateServiceArgument.HVAC_MODE in kwargs:
            # Honor the requested mode: switch mode first, then write the
            # setpoint matching it, in a single batch so a heat request can
            # never leave the device cooling on the old setpoint.
            await self.executor.async_execute_commands(
                [
                    Command(
                        name=OverkizCommand.SET_THERMOSTAT_MODE,
                        parameters=[HVAC_MODES_TO_OVERKIZ[hvac_mode]],
                    ),
                    Command(name=command, parameters=[temperature]),
                ]
            )
            return

        await self.executor.async_execute_command(command, temperature)
