"""Support for Broadlink climate devices."""

from enum import IntEnum
from typing import Any, override

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PRECISION_HALVES, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import BROADLINK_DATA, DOMAINS_AND_TYPES
from .device import BroadlinkDevice
from .entity import BroadlinkEntity


class SensorMode(IntEnum):
    """Thermostat sensor modes."""

    INNER_SENSOR_CONTROL = 0
    OUTER_SENSOR_CONTROL = 1
    INNER_SENSOR_CONTROL_OUTER_LIMIT = 2


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Broadlink climate entities."""
    device = hass.data[BROADLINK_DATA].devices[config_entry.entry_id]

    if device.api.type in DOMAINS_AND_TYPES[Platform.CLIMATE]:
        async_add_entities([BroadlinkThermostat(device)])


class BroadlinkThermostat(BroadlinkEntity, ClimateEntity):
    """Representation of a Broadlink Hysen climate entity."""

    _attr_has_entity_name = True
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF, HVACMode.AUTO]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_target_temperature_step = PRECISION_HALVES
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, device: BroadlinkDevice) -> None:
        """Initialize the climate entity."""
        super().__init__(device)
        self._attr_unique_id = device.unique_id
        self._attr_hvac_mode = None
        self.sensor_mode = SensorMode.INNER_SENSOR_CONTROL

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        temperature = kwargs[ClimateServiceArgument.TEMPERATURE]
        await self._device.async_request(self._device.api.set_temp, temperature)
        self._attr_native_target_temperature = temperature
        self.async_write_ha_state()

    @callback
    @override
    def _update_state(self, data: dict[str, Any]) -> None:
        """Update data."""
        if (sensor := data.get("sensor")) is not None:
            self.sensor_mode = SensorMode(sensor)
        if data.get("power"):
            if data.get("auto_mode"):
                self._attr_hvac_mode = HVACMode.AUTO
            else:
                self._attr_hvac_mode = HVACMode.HEAT

            if data.get("active"):
                self._attr_hvac_action = (
                    HVACAction.COOLING
                    if data.get("heating_cooling") == 1
                    else HVACAction.HEATING
                )
            else:
                self._attr_hvac_action = HVACAction.IDLE
        else:
            self._attr_hvac_mode = HVACMode.OFF
            self._attr_hvac_action = HVACAction.OFF
        if self.sensor_mode is SensorMode.OUTER_SENSOR_CONTROL:
            self._attr_native_current_temperature = data.get("external_temp")
        else:
            self._attr_native_current_temperature = data.get("room_temp")
        self._attr_native_target_temperature = data.get("thermostat_temp")
        if (svl := data.get("svl")) is not None:
            self._attr_min_temp = svl
        if (svh := data.get("svh")) is not None:
            self._attr_max_temp = svh

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        async with self._device.settings_lock:
            data = await self._device.async_request(self._device.api.get_full_status)
            await self._device.async_request(
                self._device.api.set_power,
                int(hvac_mode != HVACMode.OFF),
                remote_lock=data["remote_lock"],
                heating_cooling=(
                    0 if hvac_mode == HVACMode.HEAT else data["heating_cooling"]
                ),
            )
            if hvac_mode != HVACMode.OFF:
                mode = 0 if hvac_mode == HVACMode.HEAT else 1
                await self._device.async_request(
                    self._device.api.set_mode, mode, 0, self.sensor_mode.value
                )

        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()
