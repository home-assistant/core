"""Support for Škoda climate control."""

from typing import Any, override

from skoda_public_api.models.common import TargetTemperature
from skoda_public_api.models.enums import (
    AirConditioningState,
    AuxiliaryHeatingStartMode,
    AuxiliaryHeatingState,
    TemperatureUnit,
    VehicleCapability,
    VehicleDependentParameterName,
    VehicleOperationName,
)

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import CONF_SPIN, DOMAIN
from .coordinator import SkodaConfigEntry, SkodaUpdateCoordinator
from .entity import SkodaEntity

PARALLEL_UPDATES = 1

_REQUIRED_OPERATIONS = frozenset(
    {
        VehicleOperationName.START_AIR_CONDITIONING,
        VehicleOperationName.STOP_AIR_CONDITIONING,
    }
)

_HVAC_ACTION_MAP = {
    AirConditioningState.OFF: HVACAction.OFF,
    AirConditioningState.COMPLETED: HVACAction.OFF,
    AirConditioningState.COOLING: HVACAction.COOLING,
    AirConditioningState.HEATING: HVACAction.HEATING,
    AirConditioningState.HEATING_AUXILIARY: HVACAction.HEATING,
    AirConditioningState.VENTILATION: HVACAction.FAN,
}

_HVAC_MODE_MAP = {
    HVACAction.OFF: HVACMode.OFF,
    HVACAction.COOLING: HVACMode.HEAT_COOL,
    HVACAction.HEATING: HVACMode.HEAT_COOL,
    HVACAction.FAN: HVACMode.HEAT_COOL,
}

_AUXILIARY_HEATING_REQUIRED_OPERATIONS = frozenset(
    {
        VehicleOperationName.START_AUXILIARY_HEATING,
        VehicleOperationName.STOP_AUXILIARY_HEATING,
    }
)

_AUXILIARY_HEATING_HVAC_ACTION_MAP = {
    AuxiliaryHeatingState.OFF: HVACAction.OFF,
    AuxiliaryHeatingState.PREHEATING: HVACAction.PREHEATING,
    AuxiliaryHeatingState.HEATING: HVACAction.HEATING,
    AuxiliaryHeatingState.HEATING_AUXILIARY: HVACAction.HEATING,
    AuxiliaryHeatingState.VENTILATION: HVACAction.FAN,
}

# Used when the vehicle does not report how long its auxiliary heating runs.
_AUXILIARY_HEATING_DEFAULT_DURATION = 600

CLIMATE_DESCRIPTION = ClimateEntityDescription(
    key="air_conditioning",
    translation_key="air_conditioning",
)

AUXILIARY_HEATING_DESCRIPTION = ClimateEntityDescription(
    key="auxiliary_heating",
    translation_key="auxiliary_heating",
)


def _celsius(target: TargetTemperature | None) -> float | None:
    """Return a target temperature reported by the vehicle in Celsius."""
    if target is None:
        return None
    if target.unit == TemperatureUnit.FAHRENHEIT:
        return round(
            TemperatureConverter.convert(
                target.value,
                UnitOfTemperature.FAHRENHEIT,
                UnitOfTemperature.CELSIUS,
            ),
            1,
        )
    return target.value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkodaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Škoda climate control from ConfigEntry runtime_data."""
    coordinator = entry.runtime_data.coordinator
    vehicle_response = coordinator.data.vehicle_response
    capabilities = vehicle_response.supported_capabilities()
    operations = vehicle_response.supported_operations()

    # The operations list can be temporarily unavailable, in which case only the
    # capability is checked so a transient error does not hide the entity.
    entities: list[ClimateEntity] = []
    if VehicleCapability.AIR_CONDITIONING in capabilities and (
        operations is None or operations >= _REQUIRED_OPERATIONS
    ):
        entities.append(SkodaClimate(coordinator))

    # The auxiliary heating cannot be started without the S-PIN, so without it
    # the entity is left out.
    if (
        (spin := entry.options.get(CONF_SPIN))
        and VehicleCapability.AUXILIARY_HEATING in capabilities
        and (operations is None or operations >= _AUXILIARY_HEATING_REQUIRED_OPERATIONS)
    ):
        entities.append(SkodaAuxiliaryHeating(coordinator, spin))

    async_add_entities(entities)


class SkodaClimate(SkodaEntity, ClimateEntity):
    """Air conditioning of a Škoda vehicle."""

    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 16.0
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5

    def __init__(self, coordinator: SkodaUpdateCoordinator) -> None:
        """Initialize the climate entity."""
        self.entity_description = CLIMATE_DESCRIPTION
        super().__init__(coordinator, coordinator.vin)
        self._reported_target_temperature: float | None = None
        self._update_attrs()

    def _vehicle_target_temperature(self) -> float | None:
        """Return the target temperature reported by the vehicle in Celsius."""
        air_conditioning = self.open_api_air_conditioning
        if air_conditioning is None:
            return None
        return _celsius(air_conditioning.target_temperature)

    def _update_attrs(self) -> None:
        """Update the entity attributes from the latest vehicle data."""
        air_conditioning = self.open_api_air_conditioning
        action = (
            _HVAC_ACTION_MAP.get(air_conditioning.state)
            if air_conditioning is not None
            else None
        )
        self._attr_hvac_action = action
        self._attr_hvac_mode = _HVAC_MODE_MAP.get(action) if action else None

        # Keep a target temperature chosen in Home Assistant until the vehicle
        # reports a different one. A poll without a target does not count.
        reported = self._vehicle_target_temperature()
        if reported is not None and reported != self._reported_target_temperature:
            self._reported_target_temperature = reported
            self._attr_native_target_temperature = reported

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the climate state from the latest vehicle data."""
        self._update_attrs()
        super()._handle_coordinator_update()

    async def _async_start(self, temperature: float | None) -> None:
        """Start the air conditioning, using the vehicle's own target if unknown."""
        await self.async_send_command(
            self.coordinator.openapi.start_air_conditioning(self.vin, temperature)
        )
        self._attr_hvac_mode = HVACMode.HEAT_COOL

    async def _async_stop(self) -> None:
        """Stop the air conditioning."""
        await self.async_send_command(
            self.coordinator.openapi.stop_air_conditioning(self.vin)
        )
        self._attr_hvac_mode = HVACMode.OFF

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Start or stop the air conditioning."""
        if hvac_mode == HVACMode.HEAT_COOL:
            await self._async_start(self.native_target_temperature)
        else:
            await self._async_stop()
        self.async_write_ha_state()

    @override
    async def async_turn_on(self) -> None:
        """Start the air conditioning."""
        await self.async_set_hvac_mode(HVACMode.HEAT_COOL)

    @override
    async def async_turn_off(self) -> None:
        """Stop the air conditioning."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, applying a requested HVAC mode as well."""
        temperature: float = kwargs[ClimateServiceArgument.TEMPERATURE]
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is None:
            hvac_mode = self.hvac_mode
        elif hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_hvac_mode",
                translation_placeholders={
                    "hvac_mode": hvac_mode,
                    "hvac_modes": ", ".join(self.hvac_modes),
                },
            )
        if hvac_mode == HVACMode.HEAT_COOL:
            await self._async_start(temperature)
        elif hvac_mode == HVACMode.OFF and self.hvac_mode != HVACMode.OFF:
            await self._async_stop()
        self._attr_native_target_temperature = temperature
        self.async_write_ha_state()


class SkodaAuxiliaryHeating(SkodaEntity, ClimateEntity):
    """Auxiliary heating of a Škoda vehicle."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 16.0
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5

    def __init__(self, coordinator: SkodaUpdateCoordinator, spin: str) -> None:
        """Initialize the auxiliary heating entity."""
        self.entity_description = AUXILIARY_HEATING_DESCRIPTION
        super().__init__(coordinator, coordinator.vin)
        self._spin = spin
        self._supports_start_mode = False
        self._supports_temperature = False
        self._reported_target_temperature: float | None = None
        self._update_attrs()

    def _update_supported_parameters(self) -> None:
        """Update the optional request fields the vehicle accepts on start.

        The vehicle can temporarily not report them, in which case the last
        known ones are kept.
        """
        parameters = self.coordinator.data.vehicle_response.supported_parameters(
            VehicleOperationName.START_AUXILIARY_HEATING
        )
        if parameters is not None:
            self._supports_start_mode = (
                VehicleDependentParameterName.START_MODE in parameters
            )
            self._supports_temperature = (
                VehicleDependentParameterName.TARGET_TEMPERATURE in parameters
            )

        self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
        if self._supports_start_mode:
            self._attr_hvac_modes.append(HVACMode.FAN_ONLY)
        self._attr_supported_features = (
            ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        )
        if self._supports_temperature:
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE

    def _update_attrs(self) -> None:
        """Update the entity attributes from the latest vehicle data."""
        self._update_supported_parameters()
        auxiliary_heating = self.open_api_auxiliary_heating
        action = (
            _AUXILIARY_HEATING_HVAC_ACTION_MAP.get(auxiliary_heating.state)
            if auxiliary_heating is not None
            else None
        )
        self._attr_hvac_action = action
        if action is None:
            self._attr_hvac_mode = None
        elif action is HVACAction.OFF:
            self._attr_hvac_mode = HVACMode.OFF
        elif action is HVACAction.FAN and self._supports_start_mode:
            self._attr_hvac_mode = HVACMode.FAN_ONLY
        else:
            self._attr_hvac_mode = HVACMode.HEAT

        if not self._supports_temperature or auxiliary_heating is None:
            return
        # Keep a target temperature chosen in Home Assistant until the vehicle
        # reports a different one. A poll without a target does not count.
        reported = _celsius(auxiliary_heating.target_temperature)
        if reported is not None and reported != self._reported_target_temperature:
            self._reported_target_temperature = reported
            self._attr_native_target_temperature = reported

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the climate state from the latest vehicle data."""
        self._update_attrs()
        super()._handle_coordinator_update()

    async def _async_start(
        self, hvac_mode: HVACMode, temperature: float | None
    ) -> None:
        """Start the auxiliary heating for as long as the vehicle is set to run it."""
        auxiliary_heating = self.open_api_auxiliary_heating
        duration = (
            auxiliary_heating.duration_in_seconds
            if auxiliary_heating is not None
            else None
        ) or _AUXILIARY_HEATING_DEFAULT_DURATION

        start_mode: AuxiliaryHeatingStartMode | None = None
        if self._supports_start_mode:
            start_mode = (
                AuxiliaryHeatingStartMode.VENTILATION
                if hvac_mode == HVACMode.FAN_ONLY
                else AuxiliaryHeatingStartMode.HEATING
            )

        await self.async_send_command(
            self.coordinator.openapi.start_auxiliary_heating(
                self.vin,
                self._spin,
                duration_in_seconds=duration,
                start_mode=start_mode.value if start_mode else None,
                target_temperature=(
                    temperature
                    if self._supports_temperature and hvac_mode == HVACMode.HEAT
                    else None
                ),
            ),
            failure_key="auxiliary_heating_start_failed",
        )
        self._attr_hvac_mode = hvac_mode

    async def _async_stop(self) -> None:
        """Stop the auxiliary heating."""
        await self.async_send_command(
            self.coordinator.openapi.stop_auxiliary_heating(self.vin)
        )
        self._attr_hvac_mode = HVACMode.OFF

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Start or stop the auxiliary heating."""
        if hvac_mode == HVACMode.OFF:
            await self._async_stop()
        else:
            await self._async_start(hvac_mode, self.native_target_temperature)
        self.async_write_ha_state()

    @override
    async def async_turn_on(self) -> None:
        """Start the auxiliary heating."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    @override
    async def async_turn_off(self) -> None:
        """Stop the auxiliary heating."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, applying a requested HVAC mode as well."""
        temperature: float = kwargs[ClimateServiceArgument.TEMPERATURE]
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is None:
            hvac_mode = self.hvac_mode
        elif hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_hvac_mode",
                translation_placeholders={
                    "hvac_mode": hvac_mode,
                    "hvac_modes": ", ".join(self.hvac_modes),
                },
            )
        if hvac_mode == HVACMode.HEAT:
            await self._async_start(HVACMode.HEAT, temperature)
        elif hvac_mode == HVACMode.FAN_ONLY and self.hvac_mode != HVACMode.FAN_ONLY:
            # Ventilation takes no target, so it is only started when asked
            # for, not again for a new target while it already runs.
            await self._async_start(HVACMode.FAN_ONLY, None)
        elif hvac_mode == HVACMode.OFF and self.hvac_mode != HVACMode.OFF:
            await self._async_stop()
        self._attr_native_target_temperature = temperature
        self.async_write_ha_state()
