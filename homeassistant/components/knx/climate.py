"""Support for KNX climate entities."""

from dataclasses import asdict, dataclass
from typing import Any, Self, override

from xknx import XKNX
from xknx.devices import (
    Climate as XknxClimate,
    ClimateMode as XknxClimateMode,
    Device as XknxDevice,
)
from xknx.devices.fan import FanSpeedMode
from xknx.dpt.dpt_20 import HVACControllerMode, HVACOperationMode
from xknx.remote_value.remote_value_setpoint_shift import SetpointShiftMode

from homeassistant import config_entries
from homeassistant.components.climate import (
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_ON,
    SWING_OFF,
    SWING_ON,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import CONF_NAME, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_SYNC_STATE,
    CONTROLLER_MODES,
    CURRENT_HVAC_ACTIONS,
    KNX_MODULE_KEY,
    ClimateConf,
)
from .entity import (
    KnxUiEntity,
    KnxUiEntityPlatformController,
    KnxYamlEntity,
    _KnxEntityBase,
    build_yaml_unique_id,
)
from .knx_module import KNXModule
from .schema import ClimateSchema
from .storage.entity_store_schema import (
    ClimateKnxConfig,
    ClimateSetpointShift,
    ClimateTargetTemperature,
    ConfClimateFanSpeedMode,
    ConfSetpointShiftMode,
    KnxEntityData,
)
from .storage.knx_selector import (
    GroupAddressConfig,
    state_and_passive,
    write_address,
    write_and_passive,
)

ATTR_COMMAND_VALUE = "command_value"
CONTROLLER_MODES_INV = {value: key for key, value in CONTROLLER_MODES.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up climate(s) for KNX platform."""
    knx_module = hass.data[KNX_MODULE_KEY]
    platform = async_get_current_platform()
    knx_module.config_store.add_platform(
        platform=Platform.CLIMATE,
        controller=KnxUiEntityPlatformController(
            knx_module=knx_module,
            entity_platform=platform,
            entity_class=KnxUiClimate,
        ),
    )

    entities: list[KnxYamlEntity | KnxUiEntity] = []
    if yaml_platform_config := knx_module.config_yaml.get(Platform.CLIMATE):
        entities.extend(
            KnxYamlClimate(knx_module, entity_config)
            for entity_config in yaml_platform_config
        )
    if ui_config := knx_module.config_store.get_entity_configs(
        Platform.CLIMATE, ClimateKnxConfig
    ):
        entities.extend(
            KnxUiClimate(knx_module, unique_id, config)
            for unique_id, config in ui_config.items()
        )
    if entities:
        async_add_entities(entities)


def _create_climate_yaml(xknx: XKNX, config: ConfigType) -> XknxClimate:
    """Return a KNX Climate device to be used within XKNX."""
    sync_state = config[CONF_SYNC_STATE]
    climate_mode = XknxClimateMode(
        xknx,
        name=f"{config[CONF_NAME]} Mode",
        group_address_operation_mode=config.get(
            ClimateSchema.CONF_OPERATION_MODE_ADDRESS
        ),
        group_address_operation_mode_state=config.get(
            ClimateSchema.CONF_OPERATION_MODE_STATE_ADDRESS
        ),
        group_address_controller_status=config.get(
            ClimateSchema.CONF_CONTROLLER_STATUS_ADDRESS
        ),
        group_address_controller_status_state=config.get(
            ClimateSchema.CONF_CONTROLLER_STATUS_STATE_ADDRESS
        ),
        group_address_controller_mode=config.get(
            ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS
        ),
        group_address_controller_mode_state=config.get(
            ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS
        ),
        group_address_operation_mode_protection=config.get(
            ClimateSchema.CONF_OPERATION_MODE_FROST_PROTECTION_ADDRESS
        ),
        group_address_operation_mode_economy=config.get(
            ClimateSchema.CONF_OPERATION_MODE_NIGHT_ADDRESS
        ),
        group_address_operation_mode_comfort=config.get(
            ClimateSchema.CONF_OPERATION_MODE_COMFORT_ADDRESS
        ),
        group_address_operation_mode_standby=config.get(
            ClimateSchema.CONF_OPERATION_MODE_STANDBY_ADDRESS
        ),
        group_address_heat_cool=config.get(ClimateSchema.CONF_HEAT_COOL_ADDRESS),
        group_address_heat_cool_state=config.get(
            ClimateSchema.CONF_HEAT_COOL_STATE_ADDRESS
        ),
        sync_state=sync_state,
        operation_modes=config.get(ClimateConf.OPERATION_MODES),
        controller_modes=config.get(ClimateConf.CONTROLLER_MODES),
    )

    return XknxClimate(
        xknx,
        name=config[CONF_NAME],
        group_address_temperature=config[ClimateSchema.CONF_TEMPERATURE_ADDRESS],
        group_address_target_temperature=config.get(
            ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS
        ),
        group_address_target_temperature_state=config[
            ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS
        ],
        group_address_setpoint_shift=config.get(
            ClimateSchema.CONF_SETPOINT_SHIFT_ADDRESS
        ),
        group_address_setpoint_shift_state=config.get(
            ClimateSchema.CONF_SETPOINT_SHIFT_STATE_ADDRESS
        ),
        setpoint_shift_mode=config.get(ClimateSchema.CONF_SETPOINT_SHIFT_MODE),
        setpoint_shift_max=config[ClimateConf.SETPOINT_SHIFT_MAX],
        setpoint_shift_min=config[ClimateConf.SETPOINT_SHIFT_MIN],
        temperature_step=config[ClimateConf.TEMPERATURE_STEP],
        group_address_on_off=config.get(ClimateSchema.CONF_ON_OFF_ADDRESS),
        group_address_on_off_state=config.get(ClimateSchema.CONF_ON_OFF_STATE_ADDRESS),
        on_off_invert=config[ClimateConf.ON_OFF_INVERT],
        group_address_active_state=config.get(ClimateSchema.CONF_ACTIVE_STATE_ADDRESS),
        group_address_command_value_state=config.get(
            ClimateSchema.CONF_COMMAND_VALUE_STATE_ADDRESS
        ),
        sync_state=sync_state,
        min_temp=config.get(ClimateConf.MIN_TEMP),
        max_temp=config.get(ClimateConf.MAX_TEMP),
        mode=climate_mode,
        group_address_fan_speed=config.get(ClimateSchema.CONF_FAN_SPEED_ADDRESS),
        group_address_fan_speed_state=config.get(
            ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS
        ),
        fan_speed_mode=config[ClimateConf.FAN_SPEED_MODE],
        group_address_swing=config.get(ClimateSchema.CONF_SWING_ADDRESS),
        group_address_swing_state=config.get(ClimateSchema.CONF_SWING_STATE_ADDRESS),
        group_address_horizontal_swing=config.get(
            ClimateSchema.CONF_SWING_HORIZONTAL_ADDRESS
        ),
        group_address_horizontal_swing_state=config.get(
            ClimateSchema.CONF_SWING_HORIZONTAL_STATE_ADDRESS
        ),
        group_address_humidity_state=config.get(
            ClimateSchema.CONF_HUMIDITY_STATE_ADDRESS
        ),
    )


def _create_climate_ui(
    xknx: XKNX, conf: ClimateKnxConfig, name: str | None
) -> XknxClimate:
    """Return a KNX Climate device to be used within XKNX from UI config."""
    op_modes: list[str | HVACOperationMode] = list(HVACOperationMode)
    if conf.ignore_auto_mode:
        op_modes.remove(HVACOperationMode.AUTO)

    climate_mode = XknxClimateMode(
        xknx,
        name=f"{name} Mode" if name else None,
        group_address_operation_mode=write_address(conf.ga_operation_mode),
        group_address_operation_mode_state=state_and_passive(conf.ga_operation_mode),
        group_address_operation_mode_comfort=write_and_passive(
            conf.ga_operation_mode_comfort
        ),
        group_address_operation_mode_economy=write_and_passive(
            conf.ga_operation_mode_economy
        ),
        group_address_operation_mode_protection=write_and_passive(
            conf.ga_operation_mode_protection
        ),
        group_address_operation_mode_standby=write_and_passive(
            conf.ga_operation_mode_standby
        ),
        group_address_controller_status=write_address(conf.ga_controller_status),
        group_address_controller_status_state=state_and_passive(
            conf.ga_controller_status
        ),
        group_address_controller_mode=write_address(conf.ga_controller_mode),
        group_address_controller_mode_state=state_and_passive(conf.ga_controller_mode),
        group_address_heat_cool=write_address(conf.ga_heat_cool),
        group_address_heat_cool_state=state_and_passive(conf.ga_heat_cool),
        sync_state=conf.sync_state,
        operation_modes=op_modes,
    )

    target = conf.target_temperature
    setpoint_shift: GroupAddressConfig | None = None
    sps_mode = None
    setpoint_shift_max: float = 6
    setpoint_shift_min: float = -6
    min_temp: float | None = None
    max_temp: float | None = None
    match target:
        case ClimateSetpointShift():
            setpoint_shift = target.ga_setpoint_shift
            sps_mode = (
                SetpointShiftMode.DPT6010
                if setpoint_shift.dpt == ConfSetpointShiftMode.COUNT
                else SetpointShiftMode.DPT9002
            )
            setpoint_shift_max = target.setpoint_shift_max
            setpoint_shift_min = target.setpoint_shift_min
        case ClimateTargetTemperature():
            min_temp = target.min_temp
            max_temp = target.max_temp

    fan_speed_mode = (
        FanSpeedMode.STEP
        if conf.ga_fan_speed is not None
        and conf.ga_fan_speed.dpt == ConfClimateFanSpeedMode.STEPS
        else FanSpeedMode.PERCENT
    )

    return XknxClimate(
        xknx,
        name=name,
        group_address_temperature=state_and_passive(conf.ga_temperature_current),
        group_address_target_temperature=target.ga_temperature_target.write,
        group_address_target_temperature_state=state_and_passive(
            target.ga_temperature_target
        ),
        group_address_setpoint_shift=write_address(setpoint_shift),
        group_address_setpoint_shift_state=state_and_passive(setpoint_shift),
        setpoint_shift_mode=sps_mode,
        setpoint_shift_max=setpoint_shift_max,
        setpoint_shift_min=setpoint_shift_min,
        temperature_step=target.temperature_step,
        group_address_on_off=write_address(conf.ga_on_off),
        group_address_on_off_state=state_and_passive(conf.ga_on_off),
        on_off_invert=conf.on_off_invert,
        group_address_active_state=state_and_passive(conf.ga_active),
        group_address_command_value_state=state_and_passive(conf.ga_valve),
        sync_state=conf.sync_state,
        min_temp=min_temp,
        max_temp=max_temp,
        mode=climate_mode,
        group_address_fan_speed=write_address(conf.ga_fan_speed),
        group_address_fan_speed_state=state_and_passive(conf.ga_fan_speed),
        fan_speed_mode=fan_speed_mode,
        group_address_humidity_state=state_and_passive(conf.ga_humidity_current),
        group_address_swing=write_address(conf.ga_fan_swing),
        group_address_swing_state=state_and_passive(conf.ga_fan_swing),
        group_address_horizontal_swing=write_address(conf.ga_fan_swing_horizontal),
        group_address_horizontal_swing_state=state_and_passive(
            conf.ga_fan_swing_horizontal
        ),
    )


@dataclass
class KNXClimateExtraStoredData(ExtraStoredData):
    """Last non-off HVAC mode of a KNX climate entity, stored for restoring."""

    last_hvac_mode: HVACMode

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return asdict(self)

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize stored data from a dict."""
        try:
            last_hvac_mode = HVACMode(restored["last_hvac_mode"])
        except KeyError, ValueError:
            return None
        if last_hvac_mode is HVACMode.OFF:
            return None
        return cls(last_hvac_mode=last_hvac_mode)


class _KnxClimate(ClimateEntity, _KnxEntityBase, RestoreEntity):
    """Representation of a KNX climate device."""

    _device: XknxClimate
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_translation_key = "knx_climate"

    default_hvac_mode: HVACMode
    _last_hvac_mode: HVACMode
    fan_zero_mode: str
    _fan_modes_percentages: list[int]

    def _init_from_device_config(
        self,
        device: XknxClimate,
        default_hvac_mode: HVACMode,
        fan_max_step: int,
        fan_zero_mode: str,
    ) -> None:
        """Set attributes that depend on device config."""
        self.default_hvac_mode = default_hvac_mode
        # non-OFF HVAC mode to be used when turning on the device without on_off address
        self._last_hvac_mode = self.default_hvac_mode

        self._attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
        if device.supports_on_off:
            self._attr_supported_features |= (
                ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
            )
        if (
            device.mode is not None
            and len(device.mode.controller_modes) >= 2
            and HVACControllerMode.OFF in device.mode.controller_modes
        ):
            self._attr_supported_features |= (
                ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
            )

        if (
            device.mode is not None
            and device.mode.operation_modes  # empty list when not writable
        ):
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            self._attr_preset_modes = [
                mode.name.lower() for mode in device.mode.operation_modes
            ]

        self.fan_zero_mode = fan_zero_mode
        self._fan_modes_percentages = [
            int(100 * i / fan_max_step) for i in range(fan_max_step + 1)
        ]
        if device.fan_speed is not None and device.fan_speed.initialized:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

            if fan_max_step == 3:
                self._attr_fan_modes = [
                    fan_zero_mode,
                    FAN_LOW,
                    FAN_MEDIUM,
                    FAN_HIGH,
                ]
            elif fan_max_step == 2:
                self._attr_fan_modes = [fan_zero_mode, FAN_LOW, FAN_HIGH]
            elif fan_max_step == 1:
                self._attr_fan_modes = [fan_zero_mode, FAN_ON]
            elif device.fan_speed_mode is FanSpeedMode.STEP:
                self._attr_fan_modes = [fan_zero_mode] + [
                    str(i) for i in range(1, fan_max_step + 1)
                ]
            else:
                self._attr_fan_modes = [fan_zero_mode] + [
                    f"{percentage}%" for percentage in self._fan_modes_percentages[1:]
                ]

        if device.swing.initialized:
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = [SWING_ON, SWING_OFF]

        if device.horizontal_swing.initialized:
            self._attr_supported_features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE
            self._attr_swing_horizontal_modes = [SWING_ON, SWING_OFF]

        self._attr_target_temperature_step = device.temperature_step

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._device.temperature.value

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        return self._device.target_temperature.value

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        temp = self._device.target_temperature_min
        return temp if temp is not None else super().min_temp

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        temp = self._device.target_temperature_max
        return temp if temp is not None else super().max_temp

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        if self._device.supports_on_off:
            await self._device.turn_on()
            self.async_write_ha_state()
            return

        if (
            self._device.mode is not None
            and self._device.mode.supports_controller_mode
            and (knx_controller_mode := CONTROLLER_MODES_INV.get(self._last_hvac_mode))
            is not None
        ):
            await self._device.mode.set_controller_mode(knx_controller_mode)
            self.async_write_ha_state()

    @override
    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        if self._device.supports_on_off:
            await self._device.turn_off()
            self.async_write_ha_state()
            return

        if (
            self._device.mode is not None
            and HVACControllerMode.OFF in self._device.mode.controller_modes
        ):
            await self._device.mode.set_controller_mode(HVACControllerMode.OFF)
            self.async_write_ha_state()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        temperature = kwargs.get(ClimateServiceArgument.TEMPERATURE)
        if temperature is not None:
            await self._device.set_target_temperature(temperature)
            self.async_write_ha_state()

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return current operation ie. heat, cool, idle."""
        if self._device.supports_on_off and not self._device.is_on:
            return HVACMode.OFF
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            return CONTROLLER_MODES.get(
                self._device.mode.controller_mode, self.default_hvac_mode
            )
        return self.default_hvac_mode

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available operation/controller modes."""
        ha_controller_modes: list[HVACMode | None] = []
        if self._device.mode is not None:
            ha_controller_modes.extend(
                CONTROLLER_MODES.get(knx_controller_mode)
                for knx_controller_mode in self._device.mode.controller_modes
            )

        if self._device.supports_on_off:
            if not ha_controller_modes:
                ha_controller_modes.append(self._last_hvac_mode)
            ha_controller_modes.append(HVACMode.OFF)

        hvac_modes = sorted(set(filter(None, ha_controller_modes)))
        return (
            hvac_modes
            or [self.hvac_mode]  # mode read-only -> fall back to only current mode
        )

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return the current running hvac operation if supported.

        Need to be one of CURRENT_HVAC_*.
        """
        if self._device.supports_on_off and not self._device.is_on:
            return HVACAction.OFF
        if self._device.is_active is False:
            return HVACAction.IDLE
        if (
            self._device.mode is not None and self._device.mode.supports_controller_mode
        ) or self._device.is_active:
            return CURRENT_HVAC_ACTIONS.get(self.hvac_mode, HVACAction.IDLE)
        return None

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set controller mode."""
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            knx_controller_mode = CONTROLLER_MODES_INV.get(hvac_mode)
            if knx_controller_mode in self._device.mode.controller_modes:
                await self._device.mode.set_controller_mode(knx_controller_mode)

        if self._device.supports_on_off:
            if hvac_mode == HVACMode.OFF:
                await self._device.turn_off()
            elif not self._device.is_on:
                await self._device.turn_on()
        self.async_write_ha_state()

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current preset mode, e.g., home, away, temp.

        Requires ClimateEntityFeature.PRESET_MODE.
        """
        if self._device.mode is not None and self._device.mode.supports_operation_mode:
            return self._device.mode.operation_mode.name.lower()
        return None

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode."""
        if (
            self._device.mode is not None
            and self._device.mode.operation_modes  # empty list when not writable
        ):
            await self._device.mode.set_operation_mode(
                HVACOperationMode[preset_mode.upper()]
            )
            self.async_write_ha_state()

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""

        fan_speed = self._device.current_fan_speed

        if not fan_speed or self._attr_fan_modes is None:
            return self.fan_zero_mode

        if self._device.fan_speed_mode is FanSpeedMode.STEP:
            # DPT 5.010 fits any 1-byte value (0-255), so a gateway may report
            # a step beyond the configured fan_max_step
            if fan_speed >= len(self._attr_fan_modes):
                return None
            return self._attr_fan_modes[fan_speed]

        # Find the closest fan mode percentage
        closest_percentage = min(
            self._fan_modes_percentages[1:],  # fan_speed == 0 is handled above
            key=lambda x: abs(x - fan_speed),
        )
        return self._attr_fan_modes[
            self._fan_modes_percentages.index(closest_percentage)
        ]

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""

        if self._attr_fan_modes is None:
            return

        fan_mode_index = self._attr_fan_modes.index(fan_mode)

        if self._device.fan_speed_mode is FanSpeedMode.STEP:
            await self._device.set_fan_speed(fan_mode_index)
            return

        await self._device.set_fan_speed(self._fan_modes_percentages[fan_mode_index])

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set the swing setting."""
        await self._device.set_swing(swing_mode == SWING_ON)

    @override
    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Set the horizontal swing setting."""
        await self._device.set_horizontal_swing(swing_horizontal_mode == SWING_ON)

    @property
    @override
    def swing_mode(self) -> str | None:
        """Return the swing setting."""
        if self._device.swing.value is not None:
            return SWING_ON if self._device.swing.value else SWING_OFF
        return None

    @property
    @override
    def swing_horizontal_mode(self) -> str | None:
        """Return the horizontal swing setting."""
        if self._device.horizontal_swing.value is not None:
            return SWING_ON if self._device.horizontal_swing.value else SWING_OFF
        return None

    @property
    @override
    def current_humidity(self) -> float | None:
        """Return the current humidity."""
        return self._device.humidity.value

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return device specific state attributes."""
        attr: dict[str, Any] = {}

        if self._device.command_value.initialized:
            attr[ATTR_COMMAND_VALUE] = self._device.command_value.value
        return attr

    def _restore_last_state(
        self, last_state: State, last_hvac_mode: HVACMode | None
    ) -> None:
        """Restore on/off and modes until they are updated from the bus."""
        if (mode := self._device.mode) is not None and last_hvac_mode is not None:
            # the controller keeps this mode while turned off by the on/off address
            self._restore_controller_mode(mode, last_hvac_mode)
            self._set_last_hvac_mode(mode, last_hvac_mode)
        try:
            hvac_mode = HVACMode(last_state.state)
        except ValueError:  # unknown, unavailable or invalid
            return
        if self._device.supports_on_off:
            self._device.on.value = hvac_mode != HVACMode.OFF
        if mode is None:
            return
        if hvac_mode != HVACMode.OFF or not self._device.supports_on_off:
            self._restore_controller_mode(mode, hvac_mode)
        # a mode turn_on can't use doesn't replace the stored last hvac mode
        self._set_last_hvac_mode(mode, hvac_mode)

        # the preset_mode state attribute only exists when operation modes are writable
        # inverse of the preset_mode property: operation_mode.name.lower()
        operation_mode = HVACOperationMode.__members__.get(
            str(
                last_state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE)
            ).upper()
        )
        if (
            operation_mode is not None
            and operation_mode in mode.gather_operation_modes(only_writable=False)
            # binary operation mode addresses report standby as all zero, which xknx
            # ignores - without other standby feedback the preset would never update
            and (
                mode.remote_value_operation_mode.readable
                or mode.remote_value_controller_status.readable
                or mode.remote_value_operation_mode_standby.initialized
                or not any(
                    remote_value.initialized
                    for remote_value in (
                        mode.remote_value_operation_mode_comfort,
                        mode.remote_value_operation_mode_economy,
                        mode.remote_value_operation_mode_protection,
                    )
                )
            )
        ):
            mode.operation_mode = operation_mode

    @staticmethod
    def _restore_controller_mode(mode: XknxClimateMode, hvac_mode: HVACMode) -> None:
        """Restore the controller mode like a value received from the bus.

        hvac_mode shows any mode the state addresses can report, even if it is
        not writable.
        """
        if (
            knx_controller_mode := CONTROLLER_MODES_INV.get(hvac_mode)
        ) in mode.gather_controller_modes(only_writable=False):
            mode.controller_mode = knx_controller_mode

    @override
    async def async_added_to_hass(self) -> None:
        """Store register state change callback and start device object."""
        if (last_state := await self.async_get_last_state()) is not None:
            last_hvac_mode = None
            if (extra_data := await self.async_get_last_extra_data()) is not None and (
                stored := KNXClimateExtraStoredData.from_dict(extra_data.as_dict())
            ) is not None:
                last_hvac_mode = stored.last_hvac_mode
            self._restore_last_state(last_state, last_hvac_mode)
        await super().async_added_to_hass()
        if self._device.mode is not None:
            self._device.mode.register_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_add(self._device.mode)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Disconnect device object when removed."""
        if self._device.mode is not None:
            self._device.mode.unregister_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_remove(self._device.mode)
        await super().async_will_remove_from_hass()

    @property
    @override
    def extra_restore_state_data(self) -> KNXClimateExtraStoredData:
        """Return the last non-off HVAC mode to be restored."""
        return KNXClimateExtraStoredData(last_hvac_mode=self._last_hvac_mode)

    @override
    def after_update_callback(self, device: XknxDevice) -> None:
        """Call after device was updated."""
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            self._set_last_hvac_mode(
                self._device.mode,
                CONTROLLER_MODES.get(
                    self._device.mode.controller_mode, self.default_hvac_mode
                ),
            )
        super().after_update_callback(device)

    def _set_last_hvac_mode(self, mode: XknxClimateMode, hvac_mode: HVACMode) -> None:
        """Remember the last non-off HVAC mode.

        Without on/off address, turn_on writes it as controller mode, so only writable
        modes are kept if there are any. With on/off address, turn_on doesn't change
        the controller mode and any mode the state addresses can report is kept.
        """
        known_modes = (
            mode.controller_modes
            if not self._device.supports_on_off and mode.controller_modes
            else mode.gather_controller_modes(only_writable=False)
        )
        if (
            hvac_mode is not HVACMode.OFF
            and CONTROLLER_MODES_INV.get(hvac_mode) in known_modes
        ):
            self._last_hvac_mode = hvac_mode


class KnxYamlClimate(_KnxClimate, KnxYamlEntity):
    """Representation of a KNX climate device configured from YAML."""

    _device: XknxClimate

    def __init__(self, knx_module: KNXModule, config: ConfigType) -> None:
        """Initialize of a KNX climate device."""
        self._device = _create_climate_yaml(knx_module.xknx, config)
        super().__init__(
            knx_module=knx_module,
            unique_id=build_yaml_unique_id(
                self._device.temperature.group_address_state,
                self._device.target_temperature.group_address_state,
                self._device.target_temperature.group_address,
                self._device._setpoint_shift.group_address,  # noqa: SLF001
            ),
            entity_config=config,
        )
        default_hvac_mode: HVACMode = config[ClimateConf.DEFAULT_CONTROLLER_MODE]
        fan_max_step = config[ClimateConf.FAN_MAX_STEP]
        fan_zero_mode: str = config[ClimateConf.FAN_ZERO_MODE]
        self._init_from_device_config(
            device=self._device,
            default_hvac_mode=default_hvac_mode,
            fan_max_step=fan_max_step,
            fan_zero_mode=fan_zero_mode,
        )


class KnxUiClimate(_KnxClimate, KnxUiEntity):
    """Representation of a KNX climate device configured from the UI."""

    _device: XknxClimate

    def __init__(
        self,
        knx_module: KNXModule,
        unique_id: str,
        config: KnxEntityData[ClimateKnxConfig],
    ) -> None:
        """Initialize of a KNX climate device."""
        super().__init__(
            knx_module=knx_module,
            unique_id=unique_id,
            entity_config=config.entity,
        )
        knx_conf = config.knx
        self._device = _create_climate_ui(knx_module.xknx, knx_conf, config.entity.name)

        default_hvac_mode = HVACMode(knx_conf.default_controller_mode)
        fan_max_step = knx_conf.fan_max_step
        fan_zero_mode = knx_conf.fan_zero_mode
        self._init_from_device_config(
            device=self._device,
            default_hvac_mode=default_hvac_mode,
            fan_max_step=fan_max_step,
            fan_zero_mode=fan_zero_mode,
        )
