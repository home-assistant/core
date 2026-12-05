"""Support for Alpha2 room control unit via Alpha2 base."""

from typing import Any, override

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import PRESET_AUTO, PRESET_DAY, PRESET_NIGHT
from .coordinator import Alpha2BaseCoordinator, Alpha2ConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: Alpha2ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add Alpha2Climate entities from a config_entry."""

    coordinator = config_entry.runtime_data

    async_add_entities(
        Alpha2Climate(coordinator, heat_area_id)
        for heat_area_id in coordinator.data["heat_areas"]
    )


class Alpha2Climate(CoordinatorEntity[Alpha2BaseCoordinator], ClimateEntity):
    """Alpha2 ClimateEntity."""

    target_temperature_step = 0.2

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE
    )
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.COOL]
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_preset_modes = [PRESET_AUTO, PRESET_DAY, PRESET_NIGHT]

    def __init__(self, coordinator: Alpha2BaseCoordinator, heat_area_id: str) -> None:
        """Initialize Alpha2 ClimateEntity."""
        super().__init__(coordinator)
        self.heat_area_id = heat_area_id
        self._attr_unique_id = heat_area_id
        self._attr_name = self.heat_area["HEATAREA_NAME"]

    @property
    def heat_area(self) -> dict[str, Any]:
        """Return the heat area."""
        return self.coordinator.data["heat_areas"][self.heat_area_id]

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return float(self.heat_area.get("T_TARGET_MIN", 0.0))

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return float(self.heat_area.get("T_TARGET_MAX", 30.0))

    @property
    @override
    def native_current_temperature(self) -> float:
        """Return the current temperature."""
        return float(self.heat_area.get("T_ACTUAL", 0.0))

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return current hvac mode."""
        if self.coordinator.get_cooling():
            return HVACMode.COOL
        return HVACMode.HEAT

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        await self.coordinator.async_set_cooling(hvac_mode == HVACMode.COOL)

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return the current running hvac operation."""
        if not self.heat_area["_HEATCTRL_STATE"]:
            return HVACAction.IDLE
        if self.coordinator.get_cooling():
            return HVACAction.COOLING
        return HVACAction.HEATING

    @property
    @override
    def native_target_temperature(self) -> float:
        """Return the temperature we try to reach."""
        return float(self.heat_area.get("T_TARGET", 0.0))

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperatures."""
        if (
            target_temperature := kwargs.get(ClimateServiceArgument.TEMPERATURE)
        ) is None:
            return

        await self.coordinator.async_set_target_temperature(
            self.heat_area_id, target_temperature
        )

    @property
    @override
    def preset_mode(self) -> str:
        """Return the current preset mode."""
        if self.heat_area["HEATAREA_MODE"] == 1:
            return PRESET_DAY
        if self.heat_area["HEATAREA_MODE"] == 2:
            return PRESET_NIGHT
        return PRESET_AUTO

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new operation mode."""
        heat_area_mode = 0
        if preset_mode == PRESET_DAY:
            heat_area_mode = 1
        elif preset_mode == PRESET_NIGHT:
            heat_area_mode = 2

        await self.coordinator.async_set_heat_area_mode(
            self.heat_area_id, heat_area_mode
        )
