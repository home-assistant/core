"""Support for DynamicHvacZone."""

from typing import Any, cast, override

from pyoverkiz.enums import (
    OverkizAttribute,
    OverkizCommand,
    OverkizCommandParam,
    OverkizState,
)
from pyoverkiz.models import Command

from homeassistant.components.climate import (
    PRESET_BOOST,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature

from ..coordinator import OverkizDataUpdateCoordinator
from ..entity import OverkizEntity

OVERKIZ_TO_HVAC_MODE: dict[str, HVACMode] = {
    OverkizCommandParam.AUTO: HVACMode.HEAT_COOL,
    OverkizCommandParam.COOL: HVACMode.COOL,
    OverkizCommandParam.DRY: HVACMode.DRY,
    OverkizCommandParam.FAN: HVACMode.FAN_ONLY,
    OverkizCommandParam.HEAT: HVACMode.HEAT,
}

HVAC_MODE_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_HVAC_MODE.items()}


class DynamicHvacZone(OverkizEntity, ClimateEntity):
    """Representation of a DynamicHvacZone (ogp:HvacZone).

    Daikin units linked through DaikinCloud use this generic widget, so the
    entity is built from the modes, options and commands the device exposes.
    """

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(
        self, device_url: str, coordinator: OverkizDataUpdateCoordinator
    ) -> None:
        """Init method."""
        super().__init__(device_url, coordinator)

        self._attr_supported_features = ClimateEntityFeature(0)
        if self.device.supports_command(OverkizCommand.SET_TARGET_TEMPERATURE):
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self._supports_on:
            self._attr_supported_features |= ClimateEntityFeature.TURN_ON
        if self._supports_off:
            self._attr_supported_features |= ClimateEntityFeature.TURN_OFF

        self._attr_target_temperature_step = cast(
            float | None,
            self.device.attributes.get_value(
                OverkizAttribute.OGP_TARGET_TEMPERATURE_STEP
            ),
        )

        if OverkizCommandParam.BOOST in cast(
            list[str],
            self.device.attributes.get_value(OverkizAttribute.CORE_SUPPORTED_OPTIONS)
            or [],
        ) and all(
            self.device.supports_command(command)
            for command in (
                OverkizCommand.ACTIVATE_OPTION,
                OverkizCommand.DEACTIVATE_OPTION,
            )
        ):
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            self._attr_preset_modes = [PRESET_NONE, PRESET_BOOST]

    @property
    def _supports_on(self) -> bool:
        return self.device.supports_command(OverkizCommand.ON)

    @property
    def _supports_off(self) -> bool:
        return self.device.supports_command(OverkizCommand.OFF)

    @property
    def _is_on(self) -> bool:
        return (
            self.device.states.get_value(OverkizState.CORE_ON_OFF)
            == OverkizCommandParam.ON
        )

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the HVAC modes the zone currently allows."""
        # An empty list of available modes is kept: the zone allows no mode now.
        if (
            modes := self.device.states.get_value(OverkizState.CORE_AVAILABLE_MODES)
        ) is None:
            modes = self.device.attributes.get_value(
                OverkizAttribute.CORE_SUPPORTED_MODES
            )
        hvac_modes = [HVACMode.OFF] if self._supports_off else []
        if not self.device.supports_command(OverkizCommand.SET_MODE):
            return hvac_modes
        hvac_modes.extend(
            OVERKIZ_TO_HVAC_MODE[mode]
            for mode in cast(list[str], modes or [])
            if mode in OVERKIZ_TO_HVAC_MODE
        )
        return hvac_modes

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC mode."""
        if not self._is_on:
            return HVACMode.OFF
        return OVERKIZ_TO_HVAC_MODE.get(
            cast(str, self.device.states.get_value(OverkizState.CORE_MODE))
        )

    def _hvac_mode_commands(self, hvac_mode: HVACMode) -> list[Command]:
        """Return the commands that set the HVAC mode, turning the zone on or off."""
        if hvac_mode == HVACMode.OFF:
            return [Command(name=OverkizCommand.OFF)]

        # Always send on: the cached on/off state only changes with the next
        # event, so a zone that was just turned off can still report on.
        # Power goes first, then the mode, as the Daikin Onecta integration does.
        commands = []
        if self._supports_on:
            commands.append(Command(name=OverkizCommand.ON))
        commands.append(
            Command(
                name=OverkizCommand.SET_MODE,
                parameters=[HVAC_MODE_TO_OVERKIZ[hvac_mode]],
            )
        )
        return commands

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode, turning the zone on when needed."""
        await self.executor.async_execute_commands(self._hvac_mode_commands(hvac_mode))

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current preset mode."""
        if OverkizCommandParam.BOOST in cast(
            list[str],
            self.device.states.get_value(OverkizState.CORE_ACTIVATED_OPTIONS) or [],
        ):
            return PRESET_BOOST
        return PRESET_NONE

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Activate or deactivate boost."""
        await self.executor.async_execute_command(
            OverkizCommand.ACTIVATE_OPTION
            if preset_mode == PRESET_BOOST
            else OverkizCommand.DEACTIVATE_OPTION,
            OverkizCommandParam.BOOST,
        )

    @property
    @override
    def min_temp(self) -> float:
        """Return the lowest target temperature the installation allows."""
        if (
            min_temp := self.device.states.get_value(
                OverkizState.CORE_TARGET_TEMPERATURE_CURRENT_LOWER_BOUND
            )
        ) is not None:
            return cast(float, min_temp)
        return super().min_temp

    @property
    @override
    def max_temp(self) -> float:
        """Return the highest target temperature the installation allows."""
        if (
            max_temp := self.device.states.get_value(
                OverkizState.CORE_TARGET_TEMPERATURE_CURRENT_UPPER_BOUND
            )
        ) is not None:
            return cast(float, max_temp)
        return super().max_temp

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return cast(
            float | None, self.device.states.get_value(OverkizState.CORE_TEMPERATURE)
        )

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return cast(
            float | None,
            self.device.states.get_value(OverkizState.CORE_TARGET_TEMPERATURE),
        )

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set a new target temperature, and the HVAC mode when given."""
        commands = [
            Command(
                name=OverkizCommand.SET_TARGET_TEMPERATURE,
                parameters=[kwargs[ClimateServiceArgument.TEMPERATURE]],
            )
        ]
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)
            commands.extend(self._hvac_mode_commands(hvac_mode))
        await self.executor.async_execute_commands(commands)

    @override
    async def async_turn_on(self) -> None:
        """Turn the zone on."""
        await self.executor.async_execute_command(OverkizCommand.ON)

    @override
    async def async_turn_off(self) -> None:
        """Turn the zone off."""
        await self.executor.async_execute_command(OverkizCommand.OFF)
