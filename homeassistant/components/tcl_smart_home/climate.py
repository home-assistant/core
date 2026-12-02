"""Climate platform for TCL Smart Home."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast, override

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from tcl_iot_cloud.model import (
    as_bool,
    enum_display_options,
    enum_options,
    find_property,
    mode_label_to_hvac,
    model_properties,
    numeric_spec,
    property_identifier,
)

from .capabilities import climate_property, has_climate
from .coordinator import TCLCoordinator, TCLDeviceData
from .entity import TCLDeviceEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[TCLCoordinator],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up TCL climate entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        TCLClimate(coordinator, device_data)
        for device_data in coordinator.devices.values()
        if has_climate(device_data.device, device_data.model)
    )


class TCLClimate(TCLDeviceEntity, ClimateEntity):
    """Map common TCL air-conditioner TSL properties to climate."""

    _attr_translation_key = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 16.0
    _attr_max_temp = 32.0
    _attr_target_temperature_step = 1.0

    def __init__(
        self, coordinator: TCLCoordinator, device_data: TCLDeviceData
    ) -> None:
        """Initialize a climate entity for one TCL device."""
        super().__init__(coordinator, device_data)
        self._attr_name = (
            "空调" if self.display_language == "zh-Hans" else "Air conditioner"
        )
        self._attr_unique_id = device_data.device_id
        self._properties = model_properties(device_data.model)
        self._power = climate_property(device_data.device, device_data.model, "power")
        self._mode = climate_property(device_data.device, device_data.model, "mode")
        self._target = climate_property(device_data.device, device_data.model, "target")
        self._fan = climate_property(device_data.device, device_data.model, "fan")
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if self._fan:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE
        if self._target:
            self._attr_min_temp = float(numeric_spec(self._target, "min", 16))
            self._attr_max_temp = float(numeric_spec(self._target, "max", 32))
            self._attr_target_temperature_step = float(
                numeric_spec(self._target, "step", 1)
            )
        self._attr_icon = "mdi:air-conditioner"

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return available HVAC modes."""
        modes = [HVACMode.OFF]
        if self._mode:
            for _, label in enum_options(self._mode):
                mapped = mode_label_to_hvac(label)
                if mapped and HVACMode(mapped) not in modes:
                    modes.append(HVACMode(mapped))
        return modes

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC mode."""
        if (
            self._power
            and as_bool(self.status.get(property_identifier(self._power))) is False
        ):
            return HVACMode.OFF
        if self._mode:
            raw = self.status.get(property_identifier(self._mode))
            for option_value, label in enum_options(self._mode):
                if str(option_value) == str(raw):
                    mapped = mode_label_to_hvac(label)
                    if mapped:
                        return HVACMode(mapped)
        return None

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        prop = find_property(
            cast(list[Mapping[str, Any]], self._properties),
            "currentTemperature",
            "indoorTemperature",
        )
        return self._number(prop)

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return self._number(self._target)

    @property
    @override
    def fan_modes(self) -> list[str]:
        """Return available fan modes."""
        if not self._fan:
            return []
        return [
            label for _, label in enum_display_options(self._fan, self.display_language)
        ]

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        if not self._fan:
            return None
        raw = self.status.get(property_identifier(self._fan))
        for option_value, label in enum_display_options(
            self._fan, self.display_language
        ):
            if str(option_value) == str(raw):
                return label
        return str(raw) if raw is not None else None

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode."""
        if hvac_mode not in self.hvac_modes:
            raise HomeAssistantError("Unsupported HVAC mode")
        if self._power:
            await self.async_set_property(
                property_identifier(self._power),
                hvac_mode != HVACMode.OFF,
            )
        if hvac_mode == HVACMode.OFF or not self._mode:
            return
        for raw, label in enum_options(self._mode):
            if mode_label_to_hvac(label) == hvac_mode:
                await self.async_set_property(property_identifier(self._mode), raw)
                return

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set target temperature, optionally with HVAC mode."""
        if (hvac_mode := kwargs.get("hvac_mode")) is not None:
            await self.async_set_hvac_mode(HVACMode(hvac_mode))
        if self._target and ATTR_TEMPERATURE in kwargs:
            value = kwargs[ATTR_TEMPERATURE]
            await self.async_set_property(property_identifier(self._target), value)

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        if not self._fan:
            return
        for raw, label in enum_display_options(self._fan, self.display_language):
            if label == fan_mode:
                await self.async_set_property(property_identifier(self._fan), raw)
                return

    def _number(self, prop: dict[str, Any] | None) -> float | None:
        if not prop:
            return None
        value = self.status.get(property_identifier(prop))
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
