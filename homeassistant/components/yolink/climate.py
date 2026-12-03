"""YoLink Thermostat."""

from typing import Any, cast, override

from yolink.device_feature import DeviceFeature
from yolink.devices.thermostat import ThermostatState, YoLinkThermostat

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_ON,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import YoLinkConfigEntry, YoLinkCoordinator
from .entity import YoLinkEntity

YOLINK_MODEL_2_HA = {
    "cool": HVACMode.COOL,
    "heat": HVACMode.HEAT,
    "auto": HVACMode.AUTO,
    "off": HVACMode.OFF,
}

HA_MODEL_2_YOLINK = {v: k for k, v in YOLINK_MODEL_2_HA.items()}

YOLINK_ACTION_2_HA = {
    "cool": HVACAction.COOLING,
    "heat": HVACAction.HEATING,
    "idle": HVACAction.IDLE,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: YoLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up YoLink Thermostat from a config entry."""
    device_coordinators = config_entry.runtime_data.device_coordinators
    entities = [
        YoLinkClimateEntity(
            config_entry, device_coordinator, cast(YoLinkThermostat, device)
        )
        for device_coordinator in device_coordinators.values()
        if (device := device_coordinator.device).supports_any_feature(
            DeviceFeature.THERMOSTAT
        )
    ]
    async_add_entities(entities)


class YoLinkClimateEntity(YoLinkEntity, ClimateEntity):
    """YoLink Climate Entity."""

    _attr_name = None

    def __init__(
        self,
        config_entry: YoLinkConfigEntry,
        coordinator: YoLinkCoordinator,
        device: YoLinkThermostat,
    ) -> None:
        """Init YoLink Thermostat."""
        super().__init__(config_entry, coordinator)
        self._device = device
        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        self._attr_unique_id = self._unique_id("_climate")  # pylint: disable=home-assistant-entity-unique-id-redundant-platform
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_fan_modes = [FAN_ON, FAN_AUTO]
        self._attr_min_temp = -10
        self._attr_max_temp = 50
        self._attr_hvac_mode = None
        self._attr_hvac_modes = [
            HVACMode.COOL,
            HVACMode.HEAT,
            HVACMode.AUTO,
            HVACMode.OFF,
        ]
        self._attr_preset_mode = None
        self._attr_preset_modes = [PRESET_NONE, PRESET_ECO]
        self._attr_supported_features = (
            ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.TURN_ON
        )

    @callback
    @override
    def update_entity_state(self, state: dict[str, Any]) -> None:
        """Update HA Entity State."""
        normal_state = state.get("state")
        if normal_state is not None:
            self._attr_native_current_temperature = normal_state.get("temperature")
            self._attr_current_humidity = normal_state.get("humidity")
            self._attr_native_target_temperature_low = normal_state.get("lowTemp")
            self._attr_native_target_temperature_high = normal_state.get("highTemp")
            self._attr_fan_mode = normal_state.get("fan")
            self._attr_hvac_mode = YOLINK_MODEL_2_HA.get(normal_state.get("mode"))
            self._attr_hvac_action = YOLINK_ACTION_2_HA.get(normal_state.get("running"))
        eco_setting = state.get("eco")
        if eco_setting is not None:
            self._attr_preset_mode = (
                PRESET_NONE if eco_setting.get("mode") == "on" else PRESET_ECO
            )
        self.async_write_ha_state()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        if (hvac_mode_id := HA_MODEL_2_YOLINK.get(hvac_mode)) is None:
            raise ValueError(f"Received an invalid hvac mode: {hvac_mode}")
        await self.coordinator.async_execute(
            self._device.set_state(ThermostatState(mode=hvac_mode_id))
        )
        await self.coordinator.async_refresh()

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        await self.coordinator.async_execute(
            self._device.set_state(ThermostatState(fan=fan_mode))
        )
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set temperature."""
        target_temp_low = kwargs.get(ClimateServiceArgument.TARGET_TEMP_LOW)
        target_temp_high = kwargs.get(ClimateServiceArgument.TARGET_TEMP_HIGH)
        if target_temp_low is not None:
            await self.coordinator.async_execute(
                self._device.set_state(ThermostatState(lowTemp=target_temp_low))
            )
            self._attr_native_target_temperature_low = target_temp_low
        if target_temp_high is not None:
            await self.coordinator.async_execute(
                self._device.set_state(ThermostatState(highTemp=target_temp_high))
            )
            self._attr_native_target_temperature_high = target_temp_high
        await self.coordinator.async_refresh()

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set preset mode."""
        eco_params = "on" if preset_mode == PRESET_ECO else "off"
        await self.coordinator.async_execute(self._device.set_eco(eco_params))
        self._attr_preset_mode = PRESET_ECO if eco_params == "on" else PRESET_NONE
        self.async_write_ha_state()
