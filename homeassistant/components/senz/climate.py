"""nVent RAYCHEM SENZ climate platform."""

from typing import Any, override

from httpx2 import RequestError
from pysenz import MODE_AUTO, Thermostat

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SENZConfigEntry, SENZDataUpdateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SENZConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SENZ climate entities from a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(
        SENZClimate(thermostat, coordinator) for thermostat in coordinator.data.values()
    )


class SENZClimate(CoordinatorEntity[SENZDataUpdateCoordinator], ClimateEntity):
    """Representation of a SENZ climate entity."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_TENTHS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.AUTO]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_max_temp = 35
    _attr_min_temp = 5
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self,
        thermostat: Thermostat,
        coordinator: SENZDataUpdateCoordinator,
    ) -> None:
        """Init SENZ climate."""
        super().__init__(coordinator)
        self._thermostat = thermostat
        self._attr_unique_id = thermostat.serial_number
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, thermostat.serial_number)},
            manufacturer="nVent Raychem",
            model="SENZ WIFI",
            name=thermostat.name,
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._thermostat = self.coordinator.data[self._thermostat.serial_number]
        self.async_write_ha_state()

    @property
    @override
    def native_current_temperature(self) -> float:
        """Return the current temperature."""
        return self._thermostat.current_temperatue

    @property
    @override
    def native_target_temperature(self) -> float:
        """Return the temperature we try to reach."""
        return self._thermostat.setpoint_temperature

    @property
    @override
    def available(self) -> bool:
        """Return True if the thermostat is available."""
        return super().available and self._thermostat.online

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation ie. auto, heat mode."""
        if self._thermostat.mode == MODE_AUTO:
            return HVACMode.AUTO
        return HVACMode.HEAT

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return current hvac action."""
        return HVACAction.HEATING if self._thermostat.is_heating else HVACAction.IDLE

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        try:
            if hvac_mode == HVACMode.AUTO:
                await self._thermostat.auto()
            else:
                await self._thermostat.manual()
        except RequestError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_attribute_error",
                translation_placeholders={
                    "attribute": "hvac mode",
                },
            ) from err
        await self.coordinator.async_request_refresh()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        temp: float = kwargs[ClimateServiceArgument.TEMPERATURE]
        try:
            await self._thermostat.manual(temp)
        except RequestError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_attribute_error",
                translation_placeholders={
                    "attribute": "target temperature",
                },
            ) from err
        await self.coordinator.async_request_refresh()
