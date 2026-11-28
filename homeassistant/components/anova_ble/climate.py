"""Climate entity for the Anova BLE integration."""

from collections.abc import Awaitable
from typing import Any, override

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import AnovaBLEError, AnovaBLETemperatureRejectedError, TemperatureUnit
from .const import DOMAIN, MAX_TEMP_C, MAX_TEMP_F, MIN_TEMP_C, MIN_TEMP_F
from .coordinator import AnovaBLEConfigEntry, AnovaBLECoordinator

PARALLEL_UPDATES = 1

UNITS = {
    TemperatureUnit.CELSIUS: (UnitOfTemperature.CELSIUS, MIN_TEMP_C, MAX_TEMP_C),
    TemperatureUnit.FAHRENHEIT: (
        UnitOfTemperature.FAHRENHEIT,
        MIN_TEMP_F,
        MAX_TEMP_F,
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnovaBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Anova climate entity."""
    async_add_entities([AnovaClimate(entry.runtime_data)])


class AnovaClimate(CoordinatorEntity[AnovaBLECoordinator], ClimateEntity):
    """The cooker's water bath."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_target_temperature_step = 0.1
    _attr_precision = 0.1

    def __init__(self, coordinator: AnovaBLECoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        address = dr.format_mac(coordinator.client.address)
        self._attr_unique_id = address
        self._attr_device_info = DeviceInfo(
            connections={(dr.CONNECTION_BLUETOOTH, address)},
            manufacturer="Anova",
            model="Precision Cooker",
            name=coordinator.config_entry.title,
        )
        self._update_attrs()

    @callback
    def _update_attrs(self) -> None:
        state = self.coordinator.data
        unit, min_temp, max_temp = UNITS[state.unit]
        self._attr_native_temperature_unit = unit
        self._attr_min_temp = min_temp
        self._attr_max_temp = max_temp
        self._attr_native_current_temperature = state.current_temperature
        self._attr_native_target_temperature = state.target_temperature
        self._attr_hvac_mode = HVACMode.HEAT if state.running else HVACMode.OFF

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        self._update_attrs()
        super()._handle_coordinator_update()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Start or stop the cooker."""
        if hvac_mode is HVACMode.HEAT:
            await self._async_command(self.coordinator.async_start_cooking())
        else:
            await self._async_command(self.coordinator.async_stop_cooking())

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, then start or stop if a mode was given."""
        await self._async_command(
            self.coordinator.async_set_target_temperature(
                kwargs[ClimateServiceArgument.TEMPERATURE], self.coordinator.data.unit
            )
        )
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(hvac_mode)

    async def _async_command(self, command: Awaitable[None]) -> None:
        try:
            await command
        except AnovaBLETemperatureRejectedError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_rejected",
            ) from err
        except AnovaBLEError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
