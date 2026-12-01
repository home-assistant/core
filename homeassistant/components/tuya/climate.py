"""Support for Tuya Climate."""

from dataclasses import dataclass
from typing import Any, cast, override

from tuya_device_handlers.definition.climate import (
    ClimateDefinition,
    get_default_definition,
)
from tuya_device_handlers.helpers.homeassistant import (
    TuyaClimateHVACMode,
    TuyaClimateSwingMode,
    TuyaUnitOfTemperature,
)
from tuya_sharing import CustomerDevice, Manager

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_ON,
    SWING_VERTICAL,
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.json import json_loads_object
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import TUYA_DISCOVERY_NEW, DeviceCategory
from .coordinator import TuyaConfigEntry
from .entity import TuyaEntity, TuyaEntityDescription
from .util import get_temperature_unit

_TUYA_TO_HA_HVACMODE_MAPPINGS = {
    TuyaClimateHVACMode.OFF: HVACMode.OFF,
    TuyaClimateHVACMode.HEAT: HVACMode.HEAT,
    TuyaClimateHVACMode.COOL: HVACMode.COOL,
    TuyaClimateHVACMode.FAN_ONLY: HVACMode.FAN_ONLY,
    TuyaClimateHVACMode.DRY: HVACMode.DRY,
    TuyaClimateHVACMode.HEAT_COOL: HVACMode.HEAT_COOL,
    TuyaClimateHVACMode.AUTO: HVACMode.AUTO,
}
_HA_TO_TUYA_HVACMODE_MAPPINGS = {v: k for k, v in _TUYA_TO_HA_HVACMODE_MAPPINGS.items()}

_TUYA_TO_HA_SWING_MAPPINGS = {
    TuyaClimateSwingMode.BOTH: SWING_BOTH,
    TuyaClimateSwingMode.HORIZONTAL: SWING_HORIZONTAL,
    TuyaClimateSwingMode.OFF: SWING_OFF,
    TuyaClimateSwingMode.ON: SWING_ON,
    TuyaClimateSwingMode.VERTICAL: SWING_VERTICAL,
}
_HA_TO_TUYA_SWING_MAPPINGS = {v: k for k, v in _TUYA_TO_HA_SWING_MAPPINGS.items()}

_HA_TO_TUYA_TEMPERATURE = {
    UnitOfTemperature.CELSIUS: TuyaUnitOfTemperature.CELSIUS,
    UnitOfTemperature.FAHRENHEIT: TuyaUnitOfTemperature.FAHRENHEIT,
}

# Each command of an infrared air conditioner (virtual remote of an IR hub)
# sends the full state of the remote and powers the unit on.
_IR_AC_POWER_ON = "PowerOn"
_IR_AC_POWER_OFF = "PowerOff"
_IR_AC_MODE = "M"
_IR_AC_TEMPERATURE = "T"
_IR_AC_FAN = "F"
_IR_AC_TUYA_TO_HA_HVACMODE = {
    0: HVACMode.COOL,
    1: HVACMode.HEAT,
    2: HVACMode.AUTO,
    3: HVACMode.FAN_ONLY,
    4: HVACMode.DRY,
}
_IR_AC_HA_TO_TUYA_HVACMODE = {v: k for k, v in _IR_AC_TUYA_TO_HA_HVACMODE.items()}
_IR_AC_TUYA_TO_HA_FAN = {0: FAN_AUTO, 1: FAN_LOW, 2: FAN_MEDIUM, 3: FAN_HIGH}
_IR_AC_HA_TO_TUYA_FAN = {v: k for k, v in _IR_AC_TUYA_TO_HA_FAN.items()}
_IR_AC_DEFAULT_TEMPERATURE = 24.0
_IR_AC_STATUS_POWER = "power"
_IR_AC_STATUS_MODE = "mode"
_IR_AC_STATUS_TEMPERATURE = "temp"
_IR_AC_STATUS_FAN = "wind"
_IR_AC_STATUS_CODES = {
    _IR_AC_STATUS_POWER,
    _IR_AC_STATUS_MODE,
    _IR_AC_STATUS_TEMPERATURE,
    _IR_AC_STATUS_FAN,
}


@dataclass(frozen=True, kw_only=True)
class TuyaClimateEntityDescription(TuyaEntityDescription, ClimateEntityDescription):
    """Describe an Tuya climate entity."""

    switch_only_hvac_mode: HVACMode


CLIMATE_DESCRIPTIONS: dict[DeviceCategory, TuyaClimateEntityDescription] = {
    DeviceCategory.DBL: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.HEAT,
    ),
    DeviceCategory.KT: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.COOL,
    ),
    DeviceCategory.MJJ: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.HEAT,
    ),
    DeviceCategory.QN: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.HEAT,
    ),
    DeviceCategory.RS: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.HEAT,
    ),
    DeviceCategory.WK: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.HEAT_COOL,
    ),
    DeviceCategory.WKF: TuyaClimateEntityDescription(
        key="",
        switch_only_hvac_mode=HVACMode.HEAT,
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TuyaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Tuya climate dynamically through Tuya discovery."""
    manager = entry.runtime_data.manager

    @callback
    def async_discover_device(device_ids: list[str]) -> None:
        """Discover and add a discovered Tuya climate."""
        entities: list[ClimateEntity] = []
        for device_id in device_ids:
            device = manager.device_map[device_id]
            if device.category == DeviceCategory.INFRARED_AC:
                if TuyaInfraredClimateEntity.is_supported(device):
                    entities.append(TuyaInfraredClimateEntity(device, manager))
                continue
            if (description := CLIMATE_DESCRIPTIONS.get(device.category)) and (
                definition := get_default_definition(
                    device,
                    _HA_TO_TUYA_TEMPERATURE.get(
                        hass.config.units.temperature_unit,
                        TuyaUnitOfTemperature.CELSIUS,
                    ),
                )
            ):
                entities.append(
                    TuyaClimateEntity(device, manager, description, definition)
                )
        async_add_entities(entities)

    async_discover_device([*manager.device_map])

    entry.async_on_unload(
        async_dispatcher_connect(hass, TUYA_DISCOVERY_NEW, async_discover_device)
    )


class TuyaClimateEntity(TuyaEntity, ClimateEntity):
    """Tuya Climate Device."""

    entity_description: TuyaClimateEntityDescription
    _attr_name = None
    _attr_target_temperature_step = 1.0

    _current_temp_unit: UnitOfTemperature | None = None
    _set_temp_unit: UnitOfTemperature | None = None

    def __init__(
        self,
        device: CustomerDevice,
        device_manager: Manager,
        description: TuyaClimateEntityDescription,
        definition: ClimateDefinition,
    ) -> None:
        """Determine which values to use."""
        super().__init__(device, device_manager, description)
        self._current_humidity_wrapper = definition.current_humidity_wrapper
        self._current_temperature = definition.current_temperature_wrapper
        self._fan_mode_wrapper = definition.fan_mode_wrapper
        self._hvac_mode_wrapper = definition.hvac_mode_wrapper
        self._preset_wrapper = definition.preset_wrapper
        self._set_temperature = definition.set_temperature_wrapper
        self._swing_wrapper = definition.swing_wrapper
        self._switch_wrapper = definition.switch_wrapper
        self._target_humidity_wrapper = definition.target_humidity_wrapper
        self._attr_native_temperature_unit = definition.temperature_unit

        if self._current_temperature:
            self._current_temp_unit = get_temperature_unit(
                device, self._current_temperature.native_unit
            )
        if self._set_temperature:
            self._set_temp_unit = get_temperature_unit(
                device, self._set_temperature.native_unit
            )

        # Get integer type data for the dpcode to set temperature, use
        # it to define min, max & step temperatures
        if definition.set_temperature_wrapper:
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE
            self._attr_max_temp = definition.set_temperature_wrapper.max_value
            self._attr_min_temp = definition.set_temperature_wrapper.min_value
            self._attr_target_temperature_step = (
                definition.set_temperature_wrapper.value_step
            )

        # Determine HVAC modes
        self._attr_hvac_modes = []
        if definition.hvac_mode_wrapper:
            self._attr_hvac_modes = [HVACMode.OFF]
            for tuya_mode in cast(
                list[TuyaClimateHVACMode], definition.hvac_mode_wrapper.options
            ):
                if (
                    ha_mode := _TUYA_TO_HA_HVACMODE_MAPPINGS.get(tuya_mode)
                ) and ha_mode != HVACMode.OFF:
                    # OFF is always added first
                    self._attr_hvac_modes.append(ha_mode)

        elif definition.switch_wrapper:
            self._attr_hvac_modes = [
                HVACMode.OFF,
                description.switch_only_hvac_mode,
            ]

        # Determine preset modes (ignore if empty options)
        if definition.preset_wrapper and definition.preset_wrapper.options:
            self._attr_preset_modes = definition.preset_wrapper.options
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            if description.switch_only_hvac_mode not in self._attr_hvac_modes:
                self._attr_hvac_modes.append(description.switch_only_hvac_mode)

        # Determine dpcode to use for setting the humidity
        if definition.target_humidity_wrapper:
            self._attr_supported_features |= ClimateEntityFeature.TARGET_HUMIDITY
            self._attr_min_humidity = round(
                definition.target_humidity_wrapper.min_value
            )
            self._attr_max_humidity = round(
                definition.target_humidity_wrapper.max_value
            )

        # Determine fan modes
        if definition.fan_mode_wrapper:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE
            self._attr_fan_modes = definition.fan_mode_wrapper.options

        # Determine swing modes
        if definition.swing_wrapper:
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = [
                ha_swing_mode
                for tuya_swing_mode in cast(
                    list[TuyaClimateSwingMode], definition.swing_wrapper.options
                )
                if (ha_swing_mode := _TUYA_TO_HA_SWING_MAPPINGS.get(tuya_swing_mode))
            ]

        if definition.switch_wrapper:
            self._attr_supported_features |= (
                ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
            )

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        commands = []
        if self._switch_wrapper:
            commands.extend(
                self._switch_wrapper.get_update_commands(
                    self.device, hvac_mode != HVACMode.OFF
                )
            )
        if (
            self._hvac_mode_wrapper
            and (tuya_mode := _HA_TO_TUYA_HVACMODE_MAPPINGS.get(hvac_mode))
            and tuya_mode in self._hvac_mode_wrapper.options
        ):
            commands.extend(
                self._hvac_mode_wrapper.get_update_commands(self.device, tuya_mode)
            )
        elif (
            hvac_mode == self.entity_description.switch_only_hvac_mode
            and self._preset_wrapper
            and self._preset_wrapper.options
            and self._read_wrapper(self._preset_wrapper) is None
        ):
            # The mode DP holds an HVAC value such as "off": select a preset.
            commands.extend(
                self._preset_wrapper.get_update_commands(
                    self.device, self._preset_wrapper.options[0]
                )
            )
        await self._async_send_commands(commands)

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new target preset mode."""
        await self._async_send_wrapper_updates(self._preset_wrapper, preset_mode)

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        await self._async_send_wrapper_updates(self._fan_mode_wrapper, fan_mode)

    @override
    async def async_set_humidity(self, humidity: int) -> None:
        """Set new target humidity."""
        await self._async_send_wrapper_updates(self._target_humidity_wrapper, humidity)

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set new target swing operation."""
        if tuya_mode := _HA_TO_TUYA_SWING_MAPPINGS.get(swing_mode):
            await self._async_send_wrapper_updates(self._swing_wrapper, tuya_mode)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        value = kwargs[ATTR_TEMPERATURE]
        if self._set_temp_unit and self._set_temp_unit != self.native_temperature_unit:
            value = TemperatureConverter.convert(
                value, self.native_temperature_unit, self._set_temp_unit
            )
        await self._async_send_wrapper_updates(self._set_temperature, value)

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        value = self._read_wrapper(self._current_temperature)
        if (
            value is not None
            and self._current_temp_unit
            and self._current_temp_unit != self.native_temperature_unit
        ):
            return TemperatureConverter.convert(
                value, self._current_temp_unit, self.native_temperature_unit
            )
        return value

    @property
    @override
    def current_humidity(self) -> int | None:
        """Return the current humidity."""
        return self._read_wrapper(self._current_humidity_wrapper)

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature currently set to be reached."""
        value = self._read_wrapper(self._set_temperature)
        if (
            value is not None
            and self._set_temp_unit
            and self._set_temp_unit != self.native_temperature_unit
        ):
            return TemperatureConverter.convert(
                value, self._set_temp_unit, self.native_temperature_unit
            )
        return value

    @property
    @override
    def target_humidity(self) -> int | None:
        """Return the humidity currently set to be reached."""
        return self._read_wrapper(self._target_humidity_wrapper)

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return hvac mode."""
        # If the switch is off, hvac mode is off.
        switch_status: bool | None
        if (switch_status := self._read_wrapper(self._switch_wrapper)) is False:
            return HVACMode.OFF

        # If we don't have a mode wrapper, return switch only mode.
        if self._hvac_mode_wrapper is None:
            if switch_status is True:
                return self.entity_description.switch_only_hvac_mode
            return None

        # If we do have a mode wrapper, check if the mode maps to an HVAC mode.
        if tuya_mode := self._read_wrapper(self._hvac_mode_wrapper):
            return _TUYA_TO_HA_HVACMODE_MAPPINGS.get(tuya_mode)

        # The mode DP holds a preset rather than an HVAC mode.
        if self._read_wrapper(self._preset_wrapper) is not None:
            return self.entity_description.switch_only_hvac_mode
        return None

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return preset mode."""
        return self._read_wrapper(self._preset_wrapper)

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return fan mode."""
        return self._read_wrapper(self._fan_mode_wrapper)

    @property
    @override
    def swing_mode(self) -> str | None:
        """Return swing mode."""
        tuya_value = self._read_wrapper(self._swing_wrapper)
        return _TUYA_TO_HA_SWING_MAPPINGS.get(tuya_value) if tuya_value else None

    @override
    async def async_turn_on(self) -> None:
        """Turn the device on, retaining current HVAC (if supported)."""
        await self._async_send_wrapper_updates(self._switch_wrapper, True)

    @override
    async def async_turn_off(self) -> None:
        """Turn the device on, retaining current HVAC (if supported)."""
        await self._async_send_wrapper_updates(self._switch_wrapper, False)


def _ir_ac_range(device: CustomerDevice, code: str) -> tuple[int, int, int] | None:
    """Return (min, max, step) of an integer IR AC function, or None."""
    if (function := device.function.get(code)) is None:
        return None
    try:
        values: dict[str, Any] = json_loads_object(function.values)
        return int(values["min"]), int(values["max"]), int(values.get("step", 1))
    except ValueError, KeyError, TypeError:
        return None


def _ir_ac_int(value: Any) -> int | None:
    """Return a status value of an IR AC as an int, or None."""
    try:
        return int(value)
    except TypeError, ValueError:
        return None


class TuyaInfraredClimateEntity(TuyaEntity, ClimateEntity):
    """Air conditioner behind a Tuya infrared hub.

    The Tuya cloud exposes these virtual remotes as devices of category
    ``infrared_ac`` with the commands PowerOn, PowerOff, M (mode),
    T (temperature) and F (fan speed). The hub remembers the state of the
    virtual remote, and every command makes it transmit one infrared frame
    holding the whole state and powers the unit on. The cloud accepts a
    single command per request.

    The remote's state is not always reported, so the entity assumes the
    state of the commands it sent, and follows the ``power``, ``mode``,
    ``temp`` and ``wind`` status when the cloud reports it. The code library
    behind the remote may not have a code for a combination of settings; the
    cloud then rejects the command and the error is raised.
    """

    _attr_assumed_state = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, device: CustomerDevice, device_manager: Manager) -> None:
        """Initialize the infrared air conditioner."""
        super().__init__(device, device_manager, TuyaEntityDescription(key=""))
        min_temp, max_temp, step = _ir_ac_range(device, _IR_AC_TEMPERATURE) or (
            16,
            30,
            1,
        )
        self._attr_min_temp = min_temp
        self._attr_max_temp = max_temp
        self._attr_target_temperature_step = step
        self._attr_native_target_temperature = min(
            max(_IR_AC_DEFAULT_TEMPERATURE, min_temp), max_temp
        )

        mode_min, mode_max, _ = _ir_ac_range(device, _IR_AC_MODE) or (0, -1, 1)
        on_modes = [
            _IR_AC_TUYA_TO_HA_HVACMODE[value]
            for value in range(mode_min, mode_max + 1)
            if value in _IR_AC_TUYA_TO_HA_HVACMODE
        ]
        self._attr_hvac_modes = [HVACMode.OFF, *on_modes]
        self._attr_hvac_mode = HVACMode.OFF
        # Mode the unit is turned on in.
        self._last_on_mode = HVACMode.COOL if HVACMode.COOL in on_modes else on_modes[0]

        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        self._attr_fan_modes: list[str] | None = None
        self._attr_fan_mode = None
        if fan_range := _ir_ac_range(device, _IR_AC_FAN):
            fan_modes = [
                _IR_AC_TUYA_TO_HA_FAN[value]
                for value in range(fan_range[0], fan_range[1] + 1)
                if value in _IR_AC_TUYA_TO_HA_FAN
            ]
            if fan_modes:
                self._attr_fan_modes = fan_modes
                self._attr_fan_mode = (
                    FAN_AUTO if FAN_AUTO in fan_modes else fan_modes[0]
                )
                self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

    @staticmethod
    def is_supported(device: CustomerDevice) -> bool:
        """Return if the device has the commands this entity needs."""
        mode_range = _ir_ac_range(device, _IR_AC_MODE)
        return (
            _IR_AC_POWER_ON in device.function
            and _IR_AC_POWER_OFF in device.function
            and mode_range is not None
            and any(
                value in _IR_AC_TUYA_TO_HA_HVACMODE
                for value in range(mode_range[0], mode_range[1] + 1)
            )
        )

    @override
    async def _process_device_update(
        self,
        updated_status_properties: list[str],
        dp_timestamps: dict[str, int] | None,
    ) -> bool:
        """Follow the remote state reported by the cloud."""
        reported = set(updated_status_properties) & _IR_AC_STATUS_CODES
        if not reported:
            return False
        status = self.device.status
        if _IR_AC_STATUS_MODE in reported:
            mode = _ir_ac_int(status.get(_IR_AC_STATUS_MODE))
            hvac_mode = (
                _IR_AC_TUYA_TO_HA_HVACMODE.get(mode) if mode is not None else None
            )
            if hvac_mode in self._attr_hvac_modes:
                self._last_on_mode = hvac_mode
                if self._attr_hvac_mode != HVACMode.OFF:
                    self._attr_hvac_mode = hvac_mode
        if _IR_AC_STATUS_POWER in reported:
            self._attr_hvac_mode = (
                self._last_on_mode if status.get(_IR_AC_STATUS_POWER) else HVACMode.OFF
            )
        if (
            _IR_AC_STATUS_TEMPERATURE in reported
            and (temperature := _ir_ac_int(status.get(_IR_AC_STATUS_TEMPERATURE)))
            is not None
        ):
            self._attr_native_target_temperature = float(temperature)
        if _IR_AC_STATUS_FAN in reported:
            fan = _ir_ac_int(status.get(_IR_AC_STATUS_FAN))
            if (
                fan_mode := _IR_AC_TUYA_TO_HA_FAN.get(fan) if fan is not None else None
            ) in (self._attr_fan_modes or ()):
                self._attr_fan_mode = fan_mode
        return True

    async def _async_send_ir_command(self, code: str, value: Any) -> None:
        """Send one command (the cloud rejects several IR commands at once)."""
        await self._async_send_commands([{"code": code, "value": value}])

    @override
    async def async_turn_on(self) -> None:
        """Turn on in the last used mode."""
        await self._async_send_ir_command(_IR_AC_POWER_ON, _IR_AC_POWER_ON)
        self._attr_hvac_mode = self._last_on_mode
        self.async_write_ha_state()

    @override
    async def async_turn_off(self) -> None:
        """Turn off."""
        await self._async_send_ir_command(_IR_AC_POWER_OFF, _IR_AC_POWER_OFF)
        self._attr_hvac_mode = HVACMode.OFF
        self.async_write_ha_state()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new HVAC mode, powering the unit on or off as needed."""
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
            return
        await self._async_send_ir_command(
            _IR_AC_MODE, _IR_AC_HA_TO_TUYA_HVACMODE[hvac_mode]
        )
        self._attr_hvac_mode = self._last_on_mode = hvac_mode
        self.async_write_ha_state()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature (sent only while the unit is on).

        Every command powers the unit on, so while it is off the setting is
        only kept for the next time it is turned on.
        """
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(HVACMode(hvac_mode))
        temperature = round(kwargs[ATTR_TEMPERATURE])
        if self._attr_hvac_mode != HVACMode.OFF:
            await self._async_send_ir_command(_IR_AC_TEMPERATURE, temperature)
        self._attr_native_target_temperature = float(temperature)
        self.async_write_ha_state()

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new fan mode (sent only while the unit is on)."""
        if self._attr_hvac_mode != HVACMode.OFF:
            await self._async_send_ir_command(
                _IR_AC_FAN, _IR_AC_HA_TO_TUYA_FAN[fan_mode]
            )
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()
