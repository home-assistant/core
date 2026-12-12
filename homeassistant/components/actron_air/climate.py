"""Climate platform for Actron Air integration."""

from collections.abc import Callable
from typing import Any, override

from actron_neo_api import ActronAirStatus, ActronAirZone

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import ActronAirConfigEntry, ActronAirSystemCoordinator
from .entity import ActronAirAcEntity, ActronAirZoneEntity, actron_air_command

PARALLEL_UPDATES = 0

FAN_MODE_MAPPING_ACTRONAIR_TO_HA = {
    "AUTO": FAN_AUTO,
    "LOW": FAN_LOW,
    "MED": FAN_MEDIUM,
    "HIGH": FAN_HIGH,
}
FAN_MODE_MAPPING_HA_TO_ACTRONAIR = {
    v: k for k, v in FAN_MODE_MAPPING_ACTRONAIR_TO_HA.items()
}
HVAC_MODE_MAPPING_ACTRONAIR_TO_HA = {
    "COOL": HVACMode.COOL,
    "HEAT": HVACMode.HEAT,
    "FAN": HVACMode.FAN_ONLY,
    "AUTO": HVACMode.AUTO,
    "DRY": HVACMode.DRY,
    "OFF": HVACMode.OFF,
}
HVAC_MODE_MAPPING_HA_TO_ACTRONAIR = {
    v: k for k, v in HVAC_MODE_MAPPING_ACTRONAIR_TO_HA.items()
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ActronAirConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Actron Air climate entities."""
    system_coordinators = entry.runtime_data.system_coordinators

    for coordinator in system_coordinators.values():
        async_add_entities([ActronSystemClimate(coordinator)])

        def _create_zone_listener(
            coordinator: ActronAirSystemCoordinator,
        ) -> Callable[[], None]:
            added_zone_ids: set[int] = set()

            def _async_add_new_zones() -> None:
                new_zone_ids, zones = coordinator.get_new_zones(added_zone_ids)
                added_zone_ids.update(zones)
                async_add_entities(
                    ActronZoneClimate(coordinator, zones[zone_id])
                    for zone_id in new_zone_ids
                )

            return _async_add_new_zones

        add_new_zones = _create_zone_listener(coordinator)
        entry.async_on_unload(coordinator.async_add_listener(add_new_zones))
        add_new_zones()


class ActronAirClimateEntity(ClimateEntity):
    """Base class for Actron Air climate entities."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_name = None
    _attr_fan_modes = list(FAN_MODE_MAPPING_ACTRONAIR_TO_HA.values())


class ActronSystemClimate(ActronAirAcEntity, ActronAirClimateEntity):
    """Representation of the Actron Air system."""

    def __init__(
        self,
        coordinator: ActronAirSystemCoordinator,
    ) -> None:
        """Initialize an Actron Air unit."""
        super().__init__(coordinator)
        self._attr_unique_id = self._serial_number

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of supported HVAC modes."""
        modes = [
            HVAC_MODE_MAPPING_ACTRONAIR_TO_HA[mode]
            for mode in self._status.user_aircon_settings.supported_modes
            if mode in HVAC_MODE_MAPPING_ACTRONAIR_TO_HA
        ]
        modes.append(HVACMode.OFF)
        return modes

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature that can be set."""
        return self._status.min_temp

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature that can be set."""
        return self._status.max_temp

    @property
    def _status(self) -> ActronAirStatus:
        """Get the current status from the coordinator."""
        return self.coordinator.data

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC mode."""
        if not self._status.user_aircon_settings.is_on:
            return HVACMode.OFF

        mode = self._status.user_aircon_settings.mode
        return HVAC_MODE_MAPPING_ACTRONAIR_TO_HA.get(mode)

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        fan_mode = self._status.user_aircon_settings.base_fan_mode
        return FAN_MODE_MAPPING_ACTRONAIR_TO_HA.get(fan_mode)

    @property
    @override
    def current_humidity(self) -> float:
        """Return the current humidity."""
        return self._status.master_info.live_humidity_pc

    @property
    @override
    def native_current_temperature(self) -> float:
        """Return the current temperature."""
        return self._status.master_info.live_temp_c

    @property
    @override
    def native_target_temperature(self) -> float:
        """Return the target temperature."""
        return self._status.user_aircon_settings.current_setpoint

    @actron_air_command
    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set a new fan mode."""
        api_fan_mode = FAN_MODE_MAPPING_HA_TO_ACTRONAIR[fan_mode]
        await self._status.user_aircon_settings.set_fan_mode(api_fan_mode)

    @actron_air_command
    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        ac_mode = HVAC_MODE_MAPPING_HA_TO_ACTRONAIR[hvac_mode]
        await self._status.ac_system.set_system_mode(ac_mode)

    @actron_air_command
    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the temperature."""
        if (temperature := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_missing",
            )
        await self._status.user_aircon_settings.set_temperature(temperature=temperature)


class ActronZoneClimate(ActronAirZoneEntity, ActronAirClimateEntity):
    """Representation of a zone within the Actron Air system."""

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        coordinator: ActronAirSystemCoordinator,
        zone: ActronAirZone,
    ) -> None:
        """Initialize an Actron Air unit."""
        super().__init__(coordinator, zone)
        self._attr_unique_id: str = self._zone_identifier

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of supported HVAC modes."""
        status = self.coordinator.data
        modes = [
            HVAC_MODE_MAPPING_ACTRONAIR_TO_HA[mode]
            for mode in status.user_aircon_settings.supported_modes
            if mode in HVAC_MODE_MAPPING_ACTRONAIR_TO_HA
        ]
        modes.append(HVACMode.OFF)
        return modes

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature that can be set."""
        return self._zone.min_temp

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature that can be set."""
        return self._zone.max_temp

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC mode."""
        if self._zone.is_active:
            mode = self._zone.hvac_mode
            return HVAC_MODE_MAPPING_ACTRONAIR_TO_HA.get(mode)
        return HVACMode.OFF

    @property
    @override
    def current_humidity(self) -> float | None:
        """Return the current humidity."""
        return self._zone.humidity

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._zone.live_temp_c

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return self._zone.current_setpoint

    @actron_air_command
    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        is_enabled = hvac_mode != HVACMode.OFF
        await self._zone.enable(is_enabled)

    @actron_air_command
    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the temperature."""
        if (temperature := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_missing",
            )
        await self._zone.set_temperature(temperature=temperature)
