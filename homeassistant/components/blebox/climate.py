"""BleBox climate entity."""

from typing import Any, override

import blebox_uniapi.climate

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

from .coordinator import BleBoxConfigEntry
from .entity import BleBoxEntity
from .util import blebox_command

PARALLEL_UPDATES = 1

BLEBOX_TO_HVACMODE = {
    0: HVACMode.OFF,
    1: HVACMode.HEAT,
    2: HVACMode.COOL,
}

BLEBOX_TO_HVACACTION = {
    0: HVACAction.IDLE,
    1: HVACAction.HEATING,
    2: HVACAction.COOLING,
    3: HVACAction.IDLE,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BleBoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a BleBox climate entity."""
    coordinator = config_entry.runtime_data
    entities = [
        BleBoxClimateEntity(coordinator, feature)
        for feature in coordinator.box.features.get("climates", [])
    ]
    async_add_entities(entities)


class BleBoxClimateEntity(BleBoxEntity[blebox_uniapi.climate.Climate], ClimateEntity):
    """Representation of a BleBox climate feature (saunaBox)."""

    _attr_name = None
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and not self._feature.is_error

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return list of supported HVAC modes."""
        if self._feature.mode is None:
            return [HVACMode.OFF]
        return [HVACMode.OFF, BLEBOX_TO_HVACMODE[self._feature.mode]]

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the desired HVAC mode."""
        if self._feature.is_on is None:
            return None
        if not self._feature.is_on:
            return HVACMode.OFF
        if self._feature.mode is not None:
            return BLEBOX_TO_HVACMODE[self._feature.mode]
        return HVACMode.HEAT if self._feature.is_on else HVACMode.OFF

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return the actual current HVAC action."""
        if self._feature.hvac_action is not None:
            if not self._feature.is_on:
                return HVACAction.OFF
            return BLEBOX_TO_HVACACTION[self._feature.hvac_action]
        if not (is_on := self._feature.is_on):
            return None if is_on is None else HVACAction.OFF

        # NOTE: In practice, there's no need to handle case when is_heating is None
        return HVACAction.HEATING if self._feature.is_heating else HVACAction.IDLE

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature supported."""
        return self._feature.max_temp

    @property
    @override
    def min_temp(self) -> float:
        """Return the maximum temperature supported."""
        return self._feature.min_temp

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._feature.current

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the desired thermostat temperature."""
        return self._feature.desired

    @blebox_command
    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the climate entity mode."""
        if hvac_mode in [HVACMode.HEAT, HVACMode.COOL]:
            await self._feature.async_on()
            return

        await self._feature.async_off()

    @blebox_command
    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the thermostat temperature."""
        value = kwargs[ClimateServiceArgument.TEMPERATURE]
        await self._feature.async_set_temperature(value)
