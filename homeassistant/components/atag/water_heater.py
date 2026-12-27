"""ATAG water heater component."""

from typing import Any, override

from homeassistant.components.water_heater import (
    STATE_ECO,
    STATE_PERFORMANCE,
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
    WaterHeaterServiceArgument,
)
from homeassistant.const import STATE_OFF, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AtagConfigEntry
from .entity import AtagEntity

OPERATION_LIST = [STATE_OFF, STATE_ECO, STATE_PERFORMANCE]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AtagConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize DHW device from config entry."""
    async_add_entities(
        [AtagWaterHeater(config_entry.runtime_data, Platform.WATER_HEATER)]
    )


class AtagWaterHeater(AtagEntity, WaterHeaterEntity):
    """Representation of an ATAG water heater."""

    _attr_operation_list = OPERATION_LIST
    _attr_supported_features = WaterHeaterEntityFeature.TARGET_TEMPERATURE
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    @property
    @override
    def native_current_temperature(self) -> float:
        """Return the current temperature."""
        return self.coordinator.atag.dhw.temperature

    @property
    @override
    def current_operation(self) -> str:
        """Return current operation."""
        operation = self.coordinator.atag.dhw.current_operation
        return operation if operation in OPERATION_LIST else STATE_OFF

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        if await self.coordinator.atag.dhw.set_temp(
            kwargs.get(WaterHeaterServiceArgument.TEMPERATURE)
        ):
            self.async_write_ha_state()

    @property
    @override
    def native_target_temperature(self) -> float:
        """Return the setpoint if water demand, otherwise base temp."""
        return self.coordinator.atag.dhw.target_temperature

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return self.coordinator.atag.dhw.max_temp

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return self.coordinator.atag.dhw.min_temp
