"""Support for Honeywell Lyric climate platform."""

import asyncio
from collections.abc import Coroutine
import enum
import logging
from typing import Any, override

from aiolyric.objects.device import LyricDevice
from aiolyric.objects.location import LyricLocation

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_DIFFUSE,
    FAN_ON,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import PRECISION_HALVES, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DOMAIN,
    LYRIC_EXCEPTIONS,
    LYRIC_HVAC_MODE_EMERGENCY_HEAT,
    LYRIC_HVAC_MODE_HEAT,
    PRESET_HOLD_UNTIL,
    PRESET_NO_HOLD,
    PRESET_PERMANENT_HOLD,
    PRESET_TEMPORARY_HOLD,
    PRESET_VACATION_HOLD,
)
from .coordinator import LyricConfigEntry, LyricDataUpdateCoordinator
from .entity import LyricDeviceEntity

_LOGGER = logging.getLogger(__name__)

# The setpoint to change depends on the mode, so a mode change has to finish first
PARALLEL_UPDATES = 1

# Only LCC models support presets
SUPPORT_FLAGS_LCC = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.PRESET_MODE
    | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
)
SUPPORT_FLAGS_TCC = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
)

LYRIC_HVAC_ACTION_OFF = "EquipmentOff"
LYRIC_HVAC_ACTION_HEAT = "Heat"
LYRIC_HVAC_ACTION_COOL = "Cool"

LYRIC_HVAC_MODE_OFF = "Off"
LYRIC_HVAC_MODE_COOL = "Cool"
LYRIC_HVAC_MODE_HEAT_COOL = "Auto"

LYRIC_FAN_MODE_ON = "On"
LYRIC_FAN_MODE_AUTO = "Auto"
LYRIC_FAN_MODE_DIFFUSE = "Circulate"

LYRIC_HVAC_MODES = {
    HVACMode.OFF: LYRIC_HVAC_MODE_OFF,
    HVACMode.HEAT: LYRIC_HVAC_MODE_HEAT,
    HVACMode.COOL: LYRIC_HVAC_MODE_COOL,
    HVACMode.HEAT_COOL: LYRIC_HVAC_MODE_HEAT_COOL,
}

HVAC_MODES = {
    LYRIC_HVAC_MODE_OFF: HVACMode.OFF,
    LYRIC_HVAC_MODE_HEAT: HVACMode.HEAT,
    LYRIC_HVAC_MODE_EMERGENCY_HEAT: HVACMode.HEAT,
    LYRIC_HVAC_MODE_COOL: HVACMode.COOL,
    LYRIC_HVAC_MODE_HEAT_COOL: HVACMode.HEAT_COOL,
}

LYRIC_FAN_MODES = {
    FAN_ON: LYRIC_FAN_MODE_ON,
    FAN_AUTO: LYRIC_FAN_MODE_AUTO,
    FAN_DIFFUSE: LYRIC_FAN_MODE_DIFFUSE,
}

FAN_MODES = {
    LYRIC_FAN_MODE_ON: FAN_ON,
    LYRIC_FAN_MODE_AUTO: FAN_AUTO,
    LYRIC_FAN_MODE_DIFFUSE: FAN_DIFFUSE,
}

HVAC_ACTIONS = {
    LYRIC_HVAC_ACTION_OFF: HVACAction.OFF,
    LYRIC_HVAC_ACTION_HEAT: HVACAction.HEATING,
    LYRIC_HVAC_ACTION_COOL: HVACAction.COOLING,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LyricConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Honeywell Lyric climate platform based on a config entry."""
    coordinator = entry.runtime_data

    async_add_entities(
        LyricClimate(coordinator, location, device)
        for location in coordinator.data.locations
        for device in location.devices
        if device.device_class == "Thermostat"
    )


class LyricThermostatType(enum.Enum):
    """Lyric thermostats are classified as TCC or LCC devices."""

    TCC = enum.auto()
    LCC = enum.auto()


class LyricClimate(LyricDeviceEntity, ClimateEntity):
    """Defines a Honeywell Lyric climate entity."""

    _attr_name = None
    _attr_preset_modes = [
        PRESET_NO_HOLD,
        PRESET_HOLD_UNTIL,
        PRESET_PERMANENT_HOLD,
        PRESET_TEMPORARY_HOLD,
        PRESET_VACATION_HOLD,
    ]

    def __init__(
        self,
        coordinator: LyricDataUpdateCoordinator,
        location: LyricLocation,
        device: LyricDevice,
    ) -> None:
        """Initialize Honeywell Lyric climate entity."""
        # Define thermostat type (TCC - e.g., Lyric round; LCC - e.g., T5,6)
        if device.changeable_values.thermostat_setpoint_status:
            self._attr_thermostat_type = LyricThermostatType.LCC
        else:
            self._attr_thermostat_type = LyricThermostatType.TCC

        # Use the native temperature unit from the device settings
        if device.units == "Fahrenheit":
            self._attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
            self._attr_precision = PRECISION_WHOLE
        else:
            self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
            self._attr_precision = PRECISION_HALVES

        # Setup supported hvac modes
        self._attr_hvac_modes = [HVACMode.OFF]

        # Add supported lyric thermostat features
        if LYRIC_HVAC_MODE_HEAT in device.allowed_modes:
            self._attr_hvac_modes.append(HVACMode.HEAT)

        if LYRIC_HVAC_MODE_COOL in device.allowed_modes:
            self._attr_hvac_modes.append(HVACMode.COOL)

        # TCC devices like the Lyric round do not have the Auto
        # option in allowed_modes, but still support Auto mode
        if LYRIC_HVAC_MODE_HEAT_COOL in device.allowed_modes or (
            self._attr_thermostat_type is LyricThermostatType.TCC
            and LYRIC_HVAC_MODE_HEAT in device.allowed_modes
            and LYRIC_HVAC_MODE_COOL in device.allowed_modes
        ):
            self._attr_hvac_modes.append(HVACMode.HEAT_COOL)

        # Setup supported features
        if self._attr_thermostat_type is LyricThermostatType.LCC:
            self._attr_supported_features = SUPPORT_FLAGS_LCC
        else:
            self._attr_supported_features = SUPPORT_FLAGS_TCC

        # Setup supported fan modes
        if device_fan_modes := device.settings.attributes.get("fan", {}).get(
            "allowedModes"
        ):
            self._attr_fan_modes = [
                FAN_MODES[device_fan_mode]
                for device_fan_mode in device_fan_modes
                if device_fan_mode in FAN_MODES
            ]
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

        if len(self.hvac_modes) > 1:
            self._attr_supported_features |= (
                ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
            )

        super().__init__(
            coordinator,
            location,
            device,
            f"{device.mac_id}_thermostat",
        )

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self.device.indoor_temperature

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return the current hvac action."""
        mode = self.device.operation_status.mode
        action = HVAC_ACTIONS.get(mode) if mode is not None else None
        if action == HVACAction.OFF and self.hvac_mode != HVACMode.OFF:
            action = HVACAction.IDLE
        return action

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the hvac mode."""
        mode = self.device.changeable_values.mode
        return HVAC_MODES[mode] if mode is not None else None

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        device = self.device
        if (
            device.changeable_values.auto_changeover_active
            or self.hvac_mode == HVACMode.OFF
        ):
            return None
        if self.hvac_mode == HVACMode.COOL:
            return device.changeable_values.cool_setpoint
        return device.changeable_values.heat_setpoint

    @property
    @override
    def native_target_temperature_high(self) -> float | None:
        """Return the highbound target temperature we try to reach."""
        device = self.device
        if (
            not device.changeable_values.auto_changeover_active
            or self.hvac_mode == HVACMode.OFF
        ):
            return None
        return device.changeable_values.cool_setpoint

    @property
    @override
    def native_target_temperature_low(self) -> float | None:
        """Return the lowbound target temperature we try to reach."""
        device = self.device
        if (
            not device.changeable_values.auto_changeover_active
            or self.hvac_mode == HVACMode.OFF
        ):
            return None
        return device.changeable_values.heat_setpoint

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return current preset mode."""
        return self.device.changeable_values.thermostat_setpoint_status

    def _setpoint_limits(self) -> tuple[float, float]:
        """Return the (min, max) setpoint limits that apply to the current mode.

        Heat mode uses the heat limits and cool mode uses the cool limits.
        In any other mode (heat/cool or off) both a heat and a cool setpoint
        can be set, so the range spans the limits of every allowed mode. This
        also applies while auto changeover is active, where the device reports
        a heat or cool mode but both setpoints can be set. Limits the device
        doesn't report are left out, and the defaults apply when none are left.
        """
        device = self.device
        mode = self.hvac_mode
        if device.changeable_values.auto_changeover_active:
            mode = HVACMode.HEAT_COOL
        limits: list[tuple[float | None, float | None]] = []
        if mode != HVACMode.COOL and LYRIC_HVAC_MODE_HEAT in device.allowed_modes:
            limits.append((device.min_heat_setpoint, device.max_heat_setpoint))
        if mode != HVACMode.HEAT and LYRIC_HVAC_MODE_COOL in device.allowed_modes:
            limits.append((device.min_cool_setpoint, device.max_cool_setpoint))
        if not limits:
            limits.append((device.min_heat_setpoint, device.max_heat_setpoint))
        return (
            min(
                (low for low, _ in limits if low is not None),
                default=super().min_temp,
            ),
            max(
                (high for _, high in limits if high is not None),
                default=super().max_temp,
            ),
        )

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum setpoint for the current mode."""
        return self._setpoint_limits()[0]

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum setpoint for the current mode."""
        return self._setpoint_limits()[1]

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return current fan mode."""
        device = self.device
        return FAN_MODES.get(
            device.settings.attributes.get("fan", {})
            .get("changeableValues", {})
            .get("mode")
        )

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)
        elif self.hvac_mode == HVACMode.OFF:
            return
        await self._async_update_and_refresh(
            self._async_set_temperature(**kwargs), "failed_to_set_temperature"
        )

    async def _async_set_temperature(self, **kwargs: Any) -> None:
        """Set the mode if one is given, then the setpoint that goes with it."""
        hvac_mode = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if hvac_mode is not None and not self._keeps_emergency_heat(hvac_mode):
            # aiolyric stores the accepted mode, which picks the setpoint below
            await self._async_set_hvac_mode(hvac_mode)

        if self.hvac_mode == HVACMode.OFF:
            return

        device = self.device
        target_temp_low = kwargs.get(ClimateServiceArgument.TARGET_TEMP_LOW)
        target_temp_high = kwargs.get(ClimateServiceArgument.TARGET_TEMP_HIGH)
        device_in_auto = device.changeable_values.mode == LYRIC_HVAC_MODE_HEAT_COOL

        # A TCC device is sent Heat or Cool for auto, and only reads Auto later
        if device_in_auto or hvac_mode == HVACMode.HEAT_COOL:
            if target_temp_low is None or target_temp_high is None:
                raise HomeAssistantError(
                    "Could not find target_temp_low and/or target_temp_high in"
                    " arguments"
                )

            # A TCC device that reads Auto needs the heatCoolMode value,
            # the others can skip the mode altogether
            if device_in_auto and self._attr_thermostat_type is LyricThermostatType.TCC:
                mode = device.changeable_values.heat_cool_mode
            else:
                mode = None

            _LOGGER.debug("Set temperature: %s - %s", target_temp_low, target_temp_high)
            update = self._update_thermostat(
                self.location,
                device,
                cool_setpoint=target_temp_high,
                heat_setpoint=target_temp_low,
                mode=mode,
            )
        else:
            temp = kwargs.get(ClimateServiceArgument.TEMPERATURE)
            _LOGGER.debug("Set temperature: %s", temp)
            if self.hvac_mode == HVACMode.COOL:
                update = self._update_thermostat(
                    self.location, device, cool_setpoint=temp
                )
            else:
                update = self._update_thermostat(
                    self.location, device, heat_setpoint=temp
                )
        await update

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode."""
        if self._keeps_emergency_heat(hvac_mode):
            return
        await self._async_update_and_refresh(
            self._async_set_hvac_mode(hvac_mode), "failed_to_set_hvac_mode"
        )

    def _keeps_emergency_heat(self, hvac_mode: HVACMode) -> bool:
        """Return if heat is asked for in emergency heat, which changes nothing."""
        return (
            hvac_mode == HVACMode.HEAT
            and self.device.changeable_values.mode == LYRIC_HVAC_MODE_EMERGENCY_HEAT
        )

    async def _async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode without a refresh."""
        _LOGGER.debug("HVAC mode: %s", hvac_mode)
        match self._attr_thermostat_type:
            case LyricThermostatType.TCC:
                await self._async_set_hvac_mode_tcc(hvac_mode)
            case LyricThermostatType.LCC:
                await self._async_set_hvac_mode_lcc(hvac_mode)

    async def _async_set_hvac_mode_tcc(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode for TCC devices (e.g., Lyric round)."""
        if LYRIC_HVAC_MODES[hvac_mode] == LYRIC_HVAC_MODE_HEAT_COOL:
            # If the system is off, turn it to Heat first then to Auto,
            # otherwise it turns to Auto briefly and then reverts to Off.
            # This is the behavior that happens with the native app as well,
            # so likely a bug in the api itself.
            if self.hvac_mode == HVACMode.OFF:
                _LOGGER.debug("HVAC mode passed to lyric: %s", LYRIC_HVAC_MODE_HEAT)
                await self._update_thermostat(
                    self.location,
                    self.device,
                    mode=LYRIC_HVAC_MODE_HEAT,
                    auto_changeover_active=False,
                )
                # Sleep 3 seconds before proceeding
                await asyncio.sleep(3)
                _LOGGER.debug("HVAC mode passed to lyric: %s", LYRIC_HVAC_MODE_HEAT)
                await self._update_thermostat(
                    self.location,
                    self.device,
                    mode=LYRIC_HVAC_MODE_HEAT,
                    auto_changeover_active=True,
                )
            else:
                _LOGGER.debug("HVAC mode passed to lyric: %s", self.hvac_mode)
                await self._update_thermostat(
                    self.location, self.device, auto_changeover_active=True
                )
        else:
            _LOGGER.debug("HVAC mode passed to lyric: %s", LYRIC_HVAC_MODES[hvac_mode])
            await self._update_thermostat(
                self.location,
                self.device,
                mode=LYRIC_HVAC_MODES[hvac_mode],
                auto_changeover_active=False,
            )

    async def _async_set_hvac_mode_lcc(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode for LCC devices (e.g., T5,6)."""
        _LOGGER.debug("HVAC mode passed to lyric: %s", LYRIC_HVAC_MODES[hvac_mode])
        # Set auto_changeover_active to True if the mode being passed is Auto
        # otherwise leave unchanged.
        if (
            LYRIC_HVAC_MODES[hvac_mode] == LYRIC_HVAC_MODE_HEAT_COOL
            and not self.device.changeable_values.auto_changeover_active
        ):
            auto_changeover = True
        else:
            auto_changeover = None

        await self._update_thermostat(
            self.location,
            self.device,
            mode=LYRIC_HVAC_MODES[hvac_mode],
            auto_changeover_active=auto_changeover,
        )

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set preset (PermanentHold, HoldUntil, NoHold, VacationHold) mode."""
        _LOGGER.debug("Set preset mode: %s", preset_mode)
        await self._async_update_and_refresh(
            self._update_thermostat(
                self.location, self.device, thermostat_setpoint_status=preset_mode
            ),
            "failed_to_set_preset_mode",
        )

    async def async_set_hold_time(self, time_period: str) -> None:
        """Set the time to hold until."""
        _LOGGER.debug("set_hold_time: %s", time_period)
        await self._async_update_and_refresh(
            self._update_thermostat(
                self.location,
                self.device,
                thermostat_setpoint_status=PRESET_HOLD_UNTIL,
                next_period_time=time_period,
            ),
            "failed_to_set_hold_time",
        )

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        mode = LYRIC_FAN_MODES[fan_mode]
        _LOGGER.debug("Fan mode passed to lyric: %s", mode)
        await self._async_update_and_refresh(
            self._update_fan(self.location, self.device, mode=mode),
            "failed_to_set_fan_mode",
        )

    async def _async_update_and_refresh(
        self, update: Coroutine[Any, Any, Any], translation_key: str
    ) -> None:
        """Send an update to the thermostat, then refresh the coordinator."""
        try:
            await update
        except LYRIC_EXCEPTIONS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=translation_key,
            ) from err
        finally:
            await self.coordinator.async_refresh()
