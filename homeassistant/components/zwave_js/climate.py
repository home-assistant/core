"""Representation of Z-Wave thermostats."""

import asyncio
from typing import TYPE_CHECKING, Any, cast, override

from zwave_js_server.const import SET_VALUE_SUCCESS, CommandClass
from zwave_js_server.const.command_class.thermostat import (
    THERMOSTAT_CURRENT_TEMP_PROPERTY,
    THERMOSTAT_HUMIDITY_PROPERTY,
    THERMOSTAT_MODE_PROPERTY,
    THERMOSTAT_MODE_SETPOINT_MAP,
    THERMOSTAT_OPERATING_STATE_PROPERTY,
    THERMOSTAT_SETPOINT_PROPERTY,
    ThermostatMode,
    ThermostatOperatingState,
    ThermostatSetpointType,
)
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.value import Value as ZwaveValue

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import PRECISION_TENTHS, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import DOMAIN, EVENT_METADATA_UPDATED, EVENT_VALUE_UPDATED
from .discovery_data_template import DynamicCurrentTempClimateDataTemplate
from .entity import ZWaveBaseEntity, ZwaveDiscoveryInfo
from .helpers import get_value_of_zwave_value
from .models import (
    FirmwareVersionRange,
    ValueType,
    ZWaveDiscoverySchema,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
    ZwaveValueID,
)

PARALLEL_UPDATES = 0

THERMOSTAT_MODES = [
    ThermostatMode.OFF,
    ThermostatMode.HEAT,
    ThermostatMode.COOL,
    ThermostatMode.AUTO,
    ThermostatMode.AUTO_CHANGE_OVER,
    ThermostatMode.FAN,
    ThermostatMode.DRY,
]

# Map Z-Wave HVAC Mode to Home Assistant value
# Note: We treat "auto" as "heat_cool" as most Z-Wave devices
# report auto_changeover as auto without schedule support.
ZW_HVAC_MODE_MAP: dict[int, HVACMode] = {
    ThermostatMode.OFF: HVACMode.OFF,
    ThermostatMode.HEAT: HVACMode.HEAT,
    ThermostatMode.COOL: HVACMode.COOL,
    # Z-Wave auto mode is actually heat/cool in the hass world
    ThermostatMode.AUTO: HVACMode.HEAT_COOL,
    ThermostatMode.AUXILIARY: HVACMode.HEAT,
    ThermostatMode.FAN: HVACMode.FAN_ONLY,
    ThermostatMode.FURNACE: HVACMode.HEAT,
    ThermostatMode.DRY: HVACMode.DRY,
    ThermostatMode.AUTO_CHANGE_OVER: HVACMode.HEAT_COOL,
    ThermostatMode.HEATING_ECON: HVACMode.HEAT,
    ThermostatMode.COOLING_ECON: HVACMode.COOL,
    ThermostatMode.AWAY: HVACMode.HEAT_COOL,
    ThermostatMode.FULL_POWER: HVACMode.HEAT,
}

HVAC_CURRENT_MAP: dict[int, HVACAction] = {
    ThermostatOperatingState.IDLE: HVACAction.IDLE,
    ThermostatOperatingState.PENDING_HEAT: HVACAction.IDLE,
    ThermostatOperatingState.HEATING: HVACAction.HEATING,
    ThermostatOperatingState.PENDING_COOL: HVACAction.IDLE,
    ThermostatOperatingState.COOLING: HVACAction.COOLING,
    ThermostatOperatingState.FAN_ONLY: HVACAction.FAN,
    ThermostatOperatingState.VENT_ECONOMIZER: HVACAction.FAN,
    ThermostatOperatingState.AUX_HEATING: HVACAction.HEATING,
    ThermostatOperatingState.SECOND_STAGE_HEATING: HVACAction.HEATING,
    ThermostatOperatingState.SECOND_STAGE_COOLING: HVACAction.COOLING,
    ThermostatOperatingState.SECOND_STAGE_AUX_HEAT: HVACAction.HEATING,
    ThermostatOperatingState.THIRD_STAGE_AUX_HEAT: HVACAction.HEATING,
}

ATTR_FAN_STATE = "fan_state"


def _get_temperature_unit(value: ZwaveValue | None) -> UnitOfTemperature | None:
    """Return the temperature unit of a ZwaveValue, or None if unknown."""
    if not value or not value.metadata.unit:
        return None
    unit_lower = value.metadata.unit.lower()
    if "f" in unit_lower:
        return UnitOfTemperature.FAHRENHEIT
    if "c" in unit_lower:
        return UnitOfTemperature.CELSIUS
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave climate from config entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_climate(info: ZwaveDiscoveryInfo) -> None:
        """Add Z-Wave Climate."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        entities: list[ZWaveBaseEntity] = [
            info.entity_class(config_entry, driver, info)
        ]
        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{CLIMATE_DOMAIN}",
            async_add_climate,
        )
    )


class ZWaveClimate(ZWaveBaseEntity, ClimateEntity):
    """Representation of a Z-Wave climate."""

    _attr_precision = PRECISION_TENTHS

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize thermostat."""
        super().__init__(config_entry, driver, info)
        self._hvac_modes: dict[HVACMode, int] = {}
        self._hvac_presets: dict[str, int | None] = {}
        self._unit_value: ZwaveValue | None = None
        self._last_hvac_mode_id_before_off: int | None = None

        self._current_mode = self.get_zwave_value(
            THERMOSTAT_MODE_PROPERTY, command_class=CommandClass.THERMOSTAT_MODE
        )
        self._supports_resume: bool = bool(
            self._current_mode
            and (
                str(ThermostatMode.RESUME_ON.value)
                in self._current_mode.metadata.states
            )
        )

        self._setpoint_values: dict[ThermostatSetpointType, ZwaveValue | None] = {}
        for enum in ThermostatSetpointType:
            self._setpoint_values[enum] = self.get_zwave_value(
                THERMOSTAT_SETPOINT_PROPERTY,
                command_class=CommandClass.THERMOSTAT_SETPOINT,
                value_property_key=enum.value,
                add_to_watched_value_ids=True,
            )
            # Use the first found non N/A setpoint value to always determine the
            # temperature unit
            if (
                not self._unit_value
                and enum != ThermostatSetpointType.NA
                and self._setpoint_values[enum]
            ):
                self._unit_value = self._setpoint_values[enum]
        self._operating_state = self.get_zwave_value(
            THERMOSTAT_OPERATING_STATE_PROPERTY,
            command_class=CommandClass.THERMOSTAT_OPERATING_STATE,
            add_to_watched_value_ids=True,
            check_all_endpoints=True,
        )
        self._current_temp = self.get_zwave_value(
            THERMOSTAT_CURRENT_TEMP_PROPERTY,
            command_class=CommandClass.SENSOR_MULTILEVEL,
            add_to_watched_value_ids=True,
            check_all_endpoints=True,
        )
        if not self._unit_value:
            self._unit_value = self._current_temp
        self._current_humidity = self.get_zwave_value(
            THERMOSTAT_HUMIDITY_PROPERTY,
            command_class=CommandClass.SENSOR_MULTILEVEL,
            add_to_watched_value_ids=True,
            check_all_endpoints=True,
        )
        self._fan_mode = self.get_zwave_value(
            THERMOSTAT_MODE_PROPERTY,
            CommandClass.THERMOSTAT_FAN_MODE,
            add_to_watched_value_ids=True,
            check_all_endpoints=True,
        )
        self._fan_state = self.get_zwave_value(
            THERMOSTAT_OPERATING_STATE_PROPERTY,
            CommandClass.THERMOSTAT_FAN_STATE,
            add_to_watched_value_ids=True,
            check_all_endpoints=True,
        )
        self._set_modes_and_presets()
        if self._current_mode and len(self._hvac_presets) > 1:
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            self._mode_lock = asyncio.Lock()
            self._writing_mode: int | None = None
            self._pending_modes: dict[int, int] = {}
        if HVACMode.OFF in self._hvac_modes:
            self._attr_supported_features |= ClimateEntityFeature.TURN_OFF
            # We can only support turn on if we are able to turn the device off,
            # otherwise the device can be considered always on
            if len(self._hvac_modes) > 1:
                self._attr_supported_features |= ClimateEntityFeature.TURN_ON
        # If any setpoint value exists, we can assume temperature
        # can be set
        if any(self._setpoint_values.values()):
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if HVACMode.HEAT_COOL in self.hvac_modes:
            self._attr_supported_features |= (
                ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            )
        if self._fan_mode:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

    def _setpoint_value_or_raise(
        self, setpoint_type: ThermostatSetpointType
    ) -> ZwaveValue:
        """Return a ZwaveValue for a setpoint or raise if not available."""
        if (val := self._setpoint_values[setpoint_type]) is None:
            raise ValueError("Value requested is not available")

        return val

    @callback
    def _handle_temperature_metadata_updated(self, event_data: dict[str, Any]) -> None:
        """Refresh entity state when a watched value's metadata changes."""
        if event_data["value"].value_id in self.watched_value_ids:
            self.async_write_ha_state()

    @callback
    def _handle_mode_updated(self, event_data: dict[str, Any]) -> None:
        """Match delayed reports without discarding a newer request."""
        if event_data["value"] is not self._current_mode:
            return

        if TYPE_CHECKING:
            assert self._current_mode is not None
        reported = self._current_mode.value
        target = self._writing_mode
        if target is None:
            target = next(reversed(self._pending_modes), None)
        # Reports can be coalesced. A match confirms the latest target even
        # if an earlier write requested the same mode. Resume accepts any mode.
        if reported in self._pending_modes and target not in (
            reported,
            ThermostatMode.RESUME_ON,
        ):
            if self._pending_modes[reported] > 1:
                self._pending_modes[reported] -= 1
            else:
                del self._pending_modes[reported]
            return

        self._writing_mode = None
        self._pending_modes.clear()

    @override
    async def async_added_to_hass(self) -> None:
        """Register listeners for mode and temperature metadata updates."""
        await super().async_added_to_hass()
        if self.supported_features & ClimateEntityFeature.PRESET_MODE:
            self.async_on_remove(
                self.info.node.on(EVENT_VALUE_UPDATED, self._handle_mode_updated)
            )
        self.async_on_remove(
            self.info.node.on(
                EVENT_METADATA_UPDATED, self._handle_temperature_metadata_updated
            )
        )

    def _get_temperature_value(self, zwave_value: ZwaveValue | None) -> float | None:
        """Return a temperature value converted to the entity's native unit."""
        val: float | None = get_value_of_zwave_value(zwave_value)
        if val is None:
            return None
        if (unit := _get_temperature_unit(zwave_value)) is not None and unit != (
            target_unit := self.native_temperature_unit
        ):
            return TemperatureConverter.convert(val, unit, target_unit)
        return val

    def _setpoint_temperature(
        self, setpoint_type: ThermostatSetpointType
    ) -> float | None:
        """Optionally return the temperature value of a setpoint."""
        try:
            temp = self._setpoint_value_or_raise(setpoint_type)
        except IndexError, ValueError:
            return None
        return self._get_temperature_value(temp)

    def _set_modes_and_presets(self) -> None:
        """Convert Z-Wave Thermostat modes into Home Assistant modes and presets."""
        all_modes: dict[HVACMode, int] = {}
        all_presets: dict[str, int | None] = {PRESET_NONE: None}

        # Z-Wave uses one list for both modes and presets.
        # Iterate over all Z-Wave ThermostatModes
        # and extract the hvac modes and presets.
        if self._current_mode is None:
            self._hvac_modes = {
                ZW_HVAC_MODE_MAP[ThermostatMode.HEAT]: ThermostatMode.HEAT
            }
            return
        for mode_id, mode_name in self._current_mode.metadata.states.items():
            mode_id = int(mode_id)
            if mode_id in THERMOSTAT_MODES:
                # treat value as hvac mode
                if hass_mode := ZW_HVAC_MODE_MAP.get(mode_id):
                    all_modes[hass_mode] = mode_id
            else:
                # treat value as hvac preset
                all_presets[mode_name] = mode_id

        self._hvac_modes = all_modes
        self._hvac_presets = all_presets

    @property
    def _current_mode_mapped_setpoint_enums(self) -> list[ThermostatSetpointType]:
        """Return the setpoint enums the current thermostat mode maps to."""
        if self._current_mode is None or self._current_mode.value is None:
            # Thermostat(valve) with no support for setting a mode
            # is considered heating-only
            return [ThermostatSetpointType.HEATING]
        return THERMOSTAT_MODE_SETPOINT_MAP.get(int(self._current_mode.value), [])

    @property
    def _current_mode_setpoint_enums(self) -> list[ThermostatSetpointType]:
        """Return the setpoint enums of the current mode that the device has.

        A mode that maps to two setpoints but only has one of them on the device
        gets a single target temperature for that setpoint.
        """
        return [
            setpoint_enum
            for setpoint_enum in self._current_mode_mapped_setpoint_enums
            if self._setpoint_values[setpoint_enum] is not None
        ]

    @property
    @override
    def native_temperature_unit(self) -> str:
        """Return the unit of measurement the entity reports temperatures in."""
        return _get_temperature_unit(self._unit_value) or UnitOfTemperature.CELSIUS

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return hvac operation ie. heat, cool mode."""
        if self._current_mode is None:
            # Thermostat(valve) with no support for setting
            # a mode is considered heating-only
            return HVACMode.HEAT
        if self._current_mode.value is None:
            # guard missing value
            return HVACMode.HEAT
        mode = ZW_HVAC_MODE_MAP.get(int(self._current_mode.value))
        if mode is not None and mode not in self._hvac_modes:
            return None
        return mode

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available hvac operation modes."""
        return list(self._hvac_modes)

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return the current running hvac operation if supported."""
        if not self._operating_state:
            return None
        if self._operating_state.value is None:
            # guard missing value
            return None
        return HVAC_CURRENT_MAP.get(int(self._operating_state.value))

    @property
    @override
    def current_humidity(self) -> int | None:
        """Return the current humidity level."""
        return get_value_of_zwave_value(self._current_humidity)

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._get_temperature_value(self._current_temp)

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        if (
            self._current_mode and self._current_mode.value is None
        ) or not self._current_mode_setpoint_enums:
            # guard missing value
            return None
        if len(self._current_mode_setpoint_enums) > 1:
            # current mode has a temperature range
            return None

        return self._setpoint_temperature(self._current_mode_setpoint_enums[0])

    @property
    @override
    def native_target_temperature_high(self) -> float | None:
        """Return the highbound target temperature we try to reach."""
        if (
            self._current_mode and self._current_mode.value is None
        ) or not self._current_mode_setpoint_enums:
            # guard missing value
            return None
        if len(self._current_mode_setpoint_enums) < 2:
            # current mode has a single temperature
            return None

        return self._setpoint_temperature(self._current_mode_setpoint_enums[1])

    @property
    @override
    def native_target_temperature_low(self) -> float | None:
        """Return the lowbound target temperature we try to reach."""
        if (
            self._current_mode and self._current_mode.value is None
        ) or not self._current_mode_setpoint_enums:
            # guard missing value
            return None
        if len(self._current_mode_setpoint_enums) < 2:
            # current mode has a single temperature
            return None

        return self._setpoint_temperature(self._current_mode_setpoint_enums[0])

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current preset mode, e.g., home, away, temp."""
        if self._current_mode is None or self._current_mode.value is None:
            # guard missing value
            return None
        if int(self._current_mode.value) not in THERMOSTAT_MODES:
            return_val: str = cast(
                str,
                self._current_mode.metadata.states.get(str(self._current_mode.value)),
            )
            return return_val
        return PRESET_NONE

    @property
    @override
    def preset_modes(self) -> list[str] | None:
        """Return a list of available preset modes."""
        return list(self._hvac_presets)

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        if (
            self._fan_mode
            and self._fan_mode.value is not None
            and str(self._fan_mode.value) in self._fan_mode.metadata.states
        ):
            return cast(str, self._fan_mode.metadata.states[str(self._fan_mode.value)])
        return None

    @property
    @override
    def fan_modes(self) -> list[str] | None:
        """Return the list of available fan modes."""
        if self._fan_mode and self._fan_mode.metadata.states:
            return list(self._fan_mode.metadata.states.values())
        return None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Return the optional state attributes."""
        if (
            self._fan_state
            and self._fan_state.value is not None
            and str(self._fan_state.value) in self._fan_state.metadata.states
        ):
            return {
                ATTR_FAN_STATE: self._fan_state.metadata.states[
                    str(self._fan_state.value)
                ]
            }

        return None

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        min_temp = 0.0  # Not using DEFAULT_MIN_TEMP to allow wider range
        base_unit: str = UnitOfTemperature.CELSIUS
        try:
            temp = self._setpoint_value_or_raise(self._current_mode_setpoint_enums[0])
            if temp.metadata.min is not None:
                min_temp = temp.metadata.min
                base_unit = _get_temperature_unit(temp) or self.native_temperature_unit
        # In case of any error, we fallback to the default
        except IndexError, ValueError, TypeError:
            pass

        return TemperatureConverter.convert(
            min_temp, base_unit, self.native_temperature_unit
        )

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        max_temp = 50.0  # Not using DEFAULT_MAX_TEMP to allow wider range
        base_unit: str = UnitOfTemperature.CELSIUS
        try:
            temp = self._setpoint_value_or_raise(self._current_mode_setpoint_enums[0])
            if temp.metadata.max is not None:
                max_temp = temp.metadata.max
                base_unit = _get_temperature_unit(temp) or self.native_temperature_unit
        # In case of any error, we fallback to the default
        except IndexError, ValueError, TypeError:
            pass

        return TemperatureConverter.convert(
            max_temp, base_unit, self.native_temperature_unit
        )

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        assert self._fan_mode is not None
        try:
            new_state = int(
                next(
                    state
                    for state, label in self._fan_mode.metadata.states.items()
                    if label == fan_mode
                )
            )
        except StopIteration:
            raise ValueError(f"Received an invalid fan mode: {fan_mode}") from None

        await self._async_set_value(self._fan_mode, new_state)

    def _round_setpoint(self, setpoint: ZwaveValue, temp: float) -> float:
        """Convert to the setpoint's unit and round Fahrenheit to half degrees.

        Z-Wave derives the encoded precision from the float itself, so an
        unrounded unit conversion becomes a 4-byte payload some nodes
        mis-parse. Fahrenheit thermostats step in half degrees at best.
        Precision for other units is left to Z-Wave JS. Clamp afterwards in
        case rounding pushed an already-validated value outside the device's
        range.
        """
        native_unit = self.native_temperature_unit
        setpoint_unit = _get_temperature_unit(setpoint) or native_unit
        min_temp = self.min_temp
        max_temp = self.max_temp
        if setpoint_unit != native_unit:
            temp = TemperatureConverter.convert(temp, native_unit, setpoint_unit)
            # The setpoint's own limits are already in its unit.
            if setpoint.metadata.min is not None:
                min_temp = setpoint.metadata.min
            else:
                min_temp = TemperatureConverter.convert(
                    min_temp, native_unit, setpoint_unit
                )
            if setpoint.metadata.max is not None:
                max_temp = setpoint.metadata.max
            else:
                max_temp = TemperatureConverter.convert(
                    max_temp, native_unit, setpoint_unit
                )
        if setpoint_unit != UnitOfTemperature.FAHRENHEIT:
            return temp
        rounded = round(temp * 2) / 2
        return min(max(rounded, min_temp), max_temp)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)

        if hvac_mode is not None:
            await self.async_set_hvac_mode(hvac_mode)
        setpoint_enums = self._current_mode_setpoint_enums
        mapped_setpoint_enums = self._current_mode_mapped_setpoint_enums
        if not setpoint_enums and mapped_setpoint_enums:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="setpoint_not_supported",
                translation_placeholders={"entity_id": self.entity_id},
            )
        if len(setpoint_enums) == 1:
            setpoint: ZwaveValue = self._setpoint_value_or_raise(setpoint_enums[0])
            target_temp: float | None = kwargs.get(ClimateServiceArgument.TEMPERATURE)
            if target_temp is None and len(mapped_setpoint_enums) == 2:
                # A range mode with one of its two setpoints on the device takes
                # the bound that belongs to that setpoint
                target_temp = kwargs.get(
                    ClimateServiceArgument.TARGET_TEMP_LOW
                    if setpoint_enums[0] == mapped_setpoint_enums[0]
                    else ClimateServiceArgument.TARGET_TEMP_HIGH
                )
            if target_temp is not None:
                await self._async_set_value(
                    setpoint, self._round_setpoint(setpoint, target_temp)
                )
        elif len(self._current_mode_setpoint_enums) == 2:
            setpoint_low: ZwaveValue = self._setpoint_value_or_raise(
                self._current_mode_setpoint_enums[0]
            )
            setpoint_high: ZwaveValue = self._setpoint_value_or_raise(
                self._current_mode_setpoint_enums[1]
            )
            target_temp_low: float | None = kwargs.get(
                ClimateServiceArgument.TARGET_TEMP_LOW
            )
            target_temp_high: float | None = kwargs.get(
                ClimateServiceArgument.TARGET_TEMP_HIGH
            )
            if target_temp_low is not None:
                await self._async_set_value(
                    setpoint_low, self._round_setpoint(setpoint_low, target_temp_low)
                )
            if target_temp_high is not None:
                await self._async_set_value(
                    setpoint_high,
                    self._round_setpoint(setpoint_high, target_temp_high),
                )

    def _mode_to_clear_preset(self) -> int | None:
        """Return the base mode to restore, or None if no write is needed."""
        if self._pending_modes:
            pending = next(reversed(self._pending_modes))
            # Normal modes already clear presets. Resume has no known target.
            if pending in THERMOSTAT_MODES or pending == ThermostatMode.RESUME_ON:
                return None
            hvac_mode = ZW_HVAC_MODE_MAP.get(pending)
        else:
            hvac_mode = self.hvac_mode

        if hvac_mode is None or hvac_mode not in self._hvac_modes:
            hvac_mode = next(m for m in self._hvac_modes if m != HVACMode.OFF)
        return self._hvac_modes[hvac_mode]

    async def _async_write_mode(self, mode: int | None) -> None:
        """Write a thermostat mode or clear a preset without publishing guessed state."""
        if TYPE_CHECKING:
            assert self._current_mode is not None
        if not self.supported_features & ClimateEntityFeature.PRESET_MODE:
            await self._async_set_value(self._current_mode, mode)
            return

        # A clear must not race the result of the mode write it depends on.
        async with self._mode_lock:
            if mode is None:
                mode = self._mode_to_clear_preset()
                if mode is None:
                    return

            self._writing_mode = mode
            try:
                result = await self._async_set_value(self._current_mode, mode)
                # A sleeping node queues the write without returning a result.
                if self._writing_mode is None or (
                    result is not None and result.status not in SET_VALUE_SUCCESS
                ):
                    return
                # Count outstanding writes and keep the latest target last.
                if self._pending_modes or mode != self._current_mode.value:
                    self._pending_modes[mode] = self._pending_modes.pop(mode, 0) + 1
            finally:
                self._writing_mode = None

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""

        if not self._current_mode:
            # Thermostat(valve) has no support for setting a mode, so we make it a no-op
            return

        # When turning the HVAC off from an on state, store the last HVAC mode ID so we
        # can set it again when turning the device back on.
        if hvac_mode == HVACMode.OFF and self._current_mode.value != ThermostatMode.OFF:
            self._last_hvac_mode_id_before_off = self._current_mode.value
        await self._async_write_mode(self._hvac_modes[hvac_mode])

    @override
    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        # If current mode is not off, do nothing
        if self.hvac_mode != HVACMode.OFF:
            return

        # We can safely assert here because this function can only be called if the
        # device can be turned off and on which would require the device to have the
        # current mode Z-Wave Value
        assert self._current_mode

        # If the device supports resume, use resume to get to the right mode
        if self._supports_resume:
            await self._async_write_mode(ThermostatMode.RESUME_ON)
            return

        # If we have an HVAC mode ID from before the device was turned off, set it to
        # that mode
        if self._last_hvac_mode_id_before_off is not None:
            await self._async_write_mode(self._last_hvac_mode_id_before_off)
            self._last_hvac_mode_id_before_off = None
            return

        # Attempt to set the device to the first available mode among heat_cool, heat,
        # and cool to mirror previous behavior. If none of those are available, set it
        # to the first available mode that is not off.
        try:
            hvac_mode: HVACMode = next(
                mode
                for mode in (HVACMode.HEAT_COOL, HVACMode.HEAT, HVACMode.COOL)
                if mode in self._hvac_modes
            )
        except StopIteration:
            hvac_mode = next(mode for mode in self._hvac_modes if mode != HVACMode.OFF)
        await self.async_set_hvac_mode(hvac_mode)

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new target preset mode."""
        await self._async_write_mode(self._hvac_presets[preset_mode])


class DynamicCurrentTempClimate(ZWaveClimate):
    """Thermostat that dynamically uses a different Zwave Value for current temp."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize thermostat."""
        super().__init__(config_entry, driver, info)
        self.data_template = cast(
            DynamicCurrentTempClimateDataTemplate, self.info.platform_data_template
        )

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        assert self.info.platform_data
        val = self._get_temperature_value(
            self.data_template.current_temperature_value(self.info.platform_data)
        )
        return val if val is not None else super().native_current_temperature


THERMOSTAT_MODE_SCHEMA = ZWaveValueDiscoverySchema(
    command_class={CommandClass.THERMOSTAT_MODE},
    property={THERMOSTAT_MODE_PROPERTY},
    type={ValueType.NUMBER},
)

DYNAMIC_CURRENT_TEMP_ENTITY_DESCRIPTION = ClimateEntityDescription(
    key="dynamic_current_temp"
)

# The device-specific schemas must come before the generic ones, since the
# generic thermostat mode schema also matches their primary value.
DISCOVERY_SCHEMAS: list[ZWaveDiscoverySchema] = [
    # Heatit Z-TRM6 / Z-TRM7 (same sensor-mode / endpoint mapping)
    ZWaveDiscoverySchema(
        platform=Platform.CLIMATE,
        manufacturer_id={0x019B},
        product_id={0x3001, 0x3006},
        product_type={0x0030},
        primary_value=THERMOSTAT_MODE_SCHEMA,
        data_template=DynamicCurrentTempClimateDataTemplate(
            lookup_table={
                # Floor sensor
                "Floor": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=4,
                ),
                # Internal sensor
                "Internal": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                # Internal with limit by floor sensor
                "Internal with floor limit": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                # External sensor (connected to device)
                "External": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=3,
                ),
                # External sensor (connected to device) with
                # limit by floor sensor (2x sensors)
                "External with floor limit": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=3,
                ),
                # PWER - Power regulator mode (no sensor used).
                # This mode is not supported by the climate entity.
                # Heating is set by adjusting parameter 25.
                # P25: Set % of time the relay should be active when using PWER mode.
                # (30-minute duty cycle)
                # Use the air temperature as current temperature in the climate entity
                # as we have nothing else.
                "Power regulator": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
            },
            dependent_value=ZwaveValueID(
                property_=2, command_class=CommandClass.CONFIGURATION, endpoint=0
            ),
        ),
        entity_description=DYNAMIC_CURRENT_TEMP_ENTITY_DESCRIPTION,
        entity_class=DynamicCurrentTempClimate,
    ),
    # Heatit Z-TRM3
    ZWaveDiscoverySchema(
        platform=Platform.CLIMATE,
        manufacturer_id={0x019B},
        product_id={0x0203},
        product_type={0x0003},
        primary_value=THERMOSTAT_MODE_SCHEMA,
        data_template=DynamicCurrentTempClimateDataTemplate(
            lookup_table={
                # Internal Sensor
                "A": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                "AF": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                # External Sensor
                "A2": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=3,
                ),
                "A2F": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=3,
                ),
                # Floor sensor
                "F": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=4,
                ),
            },
            dependent_value=ZwaveValueID(
                property_=2, command_class=CommandClass.CONFIGURATION, endpoint=0
            ),
        ),
        entity_description=DYNAMIC_CURRENT_TEMP_ENTITY_DESCRIPTION,
        entity_class=DynamicCurrentTempClimate,
    ),
    # Heatit Z-TRM2fx
    ZWaveDiscoverySchema(
        platform=Platform.CLIMATE,
        manufacturer_id={0x019B},
        product_id={0x0202},
        product_type={0x0003},
        firmware_version_range=FirmwareVersionRange(min="3.0"),
        primary_value=THERMOSTAT_MODE_SCHEMA,
        data_template=DynamicCurrentTempClimateDataTemplate(
            lookup_table={
                # External Sensor
                "A2": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                "A2F": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                # Floor sensor
                "F": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=3,
                ),
            },
            dependent_value=ZwaveValueID(
                property_=2, command_class=CommandClass.CONFIGURATION, endpoint=0
            ),
        ),
        entity_description=DYNAMIC_CURRENT_TEMP_ENTITY_DESCRIPTION,
        entity_class=DynamicCurrentTempClimate,
    ),
    # Namron 16A Touch Thermostat (4512744 white, 4512745 black)
    ZWaveDiscoverySchema(
        platform=Platform.CLIMATE,
        manufacturer_id={0x0438},
        product_id={0xD013, 0xD025},
        product_type={0x0200},
        primary_value=THERMOSTAT_MODE_SCHEMA,
        data_template=DynamicCurrentTempClimateDataTemplate(
            lookup_table={
                "Room sensor": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=1,
                ),
                "Floor sensor": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=2,
                ),
                # Regulates on the room sensor, the floor sensor only limits
                "Room and floor sensor": ZwaveValueID(
                    property_=THERMOSTAT_CURRENT_TEMP_PROPERTY,
                    command_class=CommandClass.SENSOR_MULTILEVEL,
                    endpoint=1,
                ),
            },
            dependent_value=ZwaveValueID(
                property_=10, command_class=CommandClass.CONFIGURATION, endpoint=0
            ),
        ),
        entity_description=DYNAMIC_CURRENT_TEMP_ENTITY_DESCRIPTION,
        entity_class=DynamicCurrentTempClimate,
    ),
    # thermostats supporting mode (and optional setpoint)
    ZWaveDiscoverySchema(
        platform=Platform.CLIMATE,
        primary_value=THERMOSTAT_MODE_SCHEMA,
        entity_description=ClimateEntityDescription(key="thermostat_mode"),
        entity_class=ZWaveClimate,
    ),
    # thermostats supporting setpoint only (and thus not mode)
    ZWaveDiscoverySchema(
        platform=Platform.CLIMATE,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.THERMOSTAT_SETPOINT},
            property={THERMOSTAT_SETPOINT_PROPERTY},
            type={ValueType.NUMBER},
        ),
        # mode must not be present to prevent dupes
        absent_values=[THERMOSTAT_MODE_SCHEMA],
        entity_description=ClimateEntityDescription(key="thermostat_setpoint"),
        entity_class=ZWaveClimate,
    ),
]
