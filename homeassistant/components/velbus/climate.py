"""Support for Velbus thermostat."""

import logging
from typing import Any, override

from velbusaio.channels import Temperature as VelbusTemp
from velbusaio.exceptions import VelbusConnectionTerminated, VelbusMemoryTimeout

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VelbusConfigEntry
from .const import DOMAIN, PRESET_MODES
from .entity import VelbusEntity, api_call
from .entity_discovery import async_setup_platform_discovery, discover_climate_entities

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VelbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Velbus climate based on config_entry."""
    await async_setup_platform_discovery(
        hass, entry, async_add_entities, discover_climate_entities, Platform.CLIMATE
    )


class VelbusClimate(VelbusEntity, ClimateEntity):
    """Representation of a Velbus thermostat."""

    _channel: VelbusTemp
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.COOL]
    _attr_preset_modes = list(PRESET_MODES)

    def __init__(self, channel: VelbusTemp, *, read_temperature_settings: bool) -> None:
        """Initialize a Velbus thermostat."""
        super().__init__(channel)
        self._read_temperature_settings = read_temperature_settings
        self._temperature_limits: dict[HVACMode, tuple[float, float]] = {}

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to updates and start reading the temperature limits."""
        await super().async_added_to_hass()
        if not self._read_temperature_settings:
            return

        settings = self._channel.get_temp_settings()
        # The classic layout uses placeholders for limits it does not report.
        if settings is None or settings.layout == "classic":
            return

        task = self.hass.async_create_background_task(
            self._async_read_temperature_limits(),
            f"Read Velbus temperature limits for {self.entity_id}",
            eager_start=False,
        )

        @callback
        def _cancel_temperature_limits_read() -> None:
            task.cancel()

        self.async_on_remove(_cancel_temperature_limits_read)

    async def _async_read_temperature_limits(self) -> None:
        """Read the thermostat's configured temperature limits."""
        try:
            values = await self._channel.refresh_temp_settings(force=False)
        except OSError, VelbusConnectionTerminated, VelbusMemoryTimeout:
            _LOGGER.debug(
                "Could not read temperature limits for %s",
                self.entity_id,
                exc_info=True,
            )
            return

        for mode, lower_key, upper_key in (
            (HVACMode.HEAT, "heat_lower", "heat_upper"),
            (HVACMode.COOL, "cool_lower", "cool_upper"),
        ):
            lower = values.get(lower_key)
            upper = values.get(upper_key)
            if lower is not None and upper is not None and lower < upper:
                self._temperature_limits[mode] = (lower, upper)

        if self._temperature_limits:
            self.async_write_ha_state()

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature for the current HVAC mode."""
        if (limits := self._temperature_limits.get(self.hvac_mode)) is not None:
            return limits[0]
        return super().min_temp

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature for the current HVAC mode."""
        if (limits := self._temperature_limits.get(self.hvac_mode)) is not None:
            return limits[1]
        return super().max_temp

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        return self._channel.get_climate_target()

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current Preset for this channel."""
        return next(
            (
                key
                for key, val in PRESET_MODES.items()
                if val == self._channel.get_climate_preset()
            ),
            None,
        )

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._channel.get_state()

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return the current hvac mode based on cool_mode message."""
        return HVACMode.COOL if self._channel.get_cool_mode() else HVACMode.HEAT

    @api_call
    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperatures."""
        if (temp := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is None:
            return
        await self._channel.set_temp(temp)
        self.async_write_ha_state()

    @api_call
    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the new preset mode."""
        await self._channel.set_preset(PRESET_MODES[preset_mode])
        self.async_write_ha_state()

    @api_call
    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the new hvac mode."""
        if hvac_mode not in self._attr_hvac_modes:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_hvac_mode",
                translation_placeholders={"hvac_mode": str(hvac_mode)},
            )
        await self._channel.set_mode(hvac_mode)
        self.async_write_ha_state()
