"""Climate entities for NuHeat thermostats."""

from datetime import datetime
from math import ceil
from typing import Any, override

from chemelex_nuheat import (
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatDataError,
    NuHeatPermissionError,
    NuHeatRateLimitError,
    ScheduleMode,
    Thermostat,
    ThermostatState,
    encode_temperature,
)

from homeassistant.components.climate import (
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import NuHeatConfigEntry
from .const import (
    DOMAIN,
    PRESET_MODES,
    PRESET_PERMANENT_HOLD,
    PRESET_RUN,
    PRESET_TEMPORARY_HOLD,
)
from .coordinator import NuHeatCoordinator

PARALLEL_UPDATES = 1

STATE_TO_MODE = {
    ThermostatState.SCHEDULED: HVACMode.AUTO,
    ThermostatState.STANDBY: HVACMode.OFF,
    ThermostatState.MANUAL: HVACMode.HEAT,
    ThermostatState.TIMED_HOLD: HVACMode.HEAT,
    ThermostatState.PERMANENT_HOLD: HVACMode.HEAT,
    ThermostatState.AMBIGUOUS_MANUAL_OR_PERMANENT_HOLD: HVACMode.HEAT,
}
STATE_TO_PRESET = {
    ThermostatState.SCHEDULED: PRESET_RUN,
    ThermostatState.TIMED_HOLD: PRESET_TEMPORARY_HOLD,
    ThermostatState.PERMANENT_HOLD: PRESET_PERMANENT_HOLD,
}
PRESET_TO_COMMAND = {
    PRESET_RUN: ScheduleMode.AUTO,
    PRESET_TEMPORARY_HOLD: ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
    PRESET_PERMANENT_HOLD: ScheduleMode.PERMANENT_HOLD,
}
COMMAND_TO_STATE = {
    ScheduleMode.AUTO: ThermostatState.SCHEDULED,
    ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE: ThermostatState.TIMED_HOLD,
    ScheduleMode.PERMANENT_HOLD: ThermostatState.PERMANENT_HOLD,
    ScheduleMode.MANUAL: ThermostatState.MANUAL,
}
SETPOINT_MODE = {
    ThermostatState.SCHEDULED: ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
    ThermostatState.TIMED_HOLD: ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
    ThermostatState.PERMANENT_HOLD: ScheduleMode.PERMANENT_HOLD,
    ThermostatState.STANDBY: ScheduleMode.PERMANENT_HOLD,
    ThermostatState.MANUAL: ScheduleMode.MANUAL,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NuHeatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the thermostats present during initial setup."""
    coordinator = entry.runtime_data
    async_add_entities(
        NuHeatClimateEntity(coordinator, serial) for serial in sorted(coordinator.data)
    )


class NuHeatClimateEntity(CoordinatorEntity[NuHeatCoordinator], ClimateEntity):
    """A NuHeat thermostat using authoritative native Celsius data."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = PRESET_MODES
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )

    def __init__(self, coordinator: NuHeatCoordinator, serial_number: str) -> None:
        """Initialize one serial-based climate entity."""
        super().__init__(coordinator)
        self._serial_number = serial_number
        self._attr_unique_id = serial_number
        self._unloading = False
        self._pending: (
            tuple[Thermostat, ThermostatState, int | None, datetime | None] | None
        ) = None

    @property
    def thermostat(self) -> Thermostat:
        """Return the latest authoritative device sample."""
        return self.coordinator.data[self._serial_number]

    @property
    @override
    def available(self) -> bool:
        return self.coordinator.is_thermostat_available(self._serial_number)

    @property
    @override
    def native_current_temperature(self) -> float | None:
        return self.thermostat.current_temperature

    @property
    @override
    def native_target_temperature(self) -> float | None:
        if self.thermostat.state is ThermostatState.STANDBY:
            return None
        return self.thermostat.target_temperature

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        return STATE_TO_MODE.get(self.thermostat.state)

    @property
    @override
    def preset_mode(self) -> str | None:
        return STATE_TO_PRESET.get(self.thermostat.state)

    @property
    @override
    def hvac_action(self) -> HVACAction:
        if self.thermostat.state is ThermostatState.STANDBY:
            return HVACAction.OFF
        return HVACAction.HEATING if self.thermostat.heating else HVACAction.IDLE

    @override
    async def async_will_remove_from_hass(self) -> None:
        self._unloading = True
        await super().async_will_remove_from_hass()

    @callback
    def _confirm_pending(self) -> None:
        if not self.available or self._pending is None:
            return
        previous, state, target, hold_until = self._pending
        sample = self.thermostat
        if (
            sample is not previous
            and sample.state is state
            and (target is None or sample.raw_target_temperature == target)
            and (hold_until is None or sample.hold_until == hold_until)
        ):
            self._pending = None

    @override
    @callback
    def _handle_coordinator_update(self) -> None:
        self._confirm_pending()
        super()._handle_coordinator_update()

    def _confirmed_sample(self) -> Thermostat:
        """Read confirmed cloud inputs for a dependent write."""
        self._confirm_pending()
        if not self.available or self._pending is not None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="command_unconfirmed"
            )
        return self.thermostat

    async def _async_command(
        self,
        mode: ScheduleMode,
        temperature: float | None = None,
        hold_until: datetime | None = None,
        *,
        standby: bool = False,
    ) -> None:
        """Send one command and use coordinator readback to confirm its inputs."""
        if self._unloading:
            raise HomeAssistantError("NuHeat is unloading")

        previous = self._pending
        self._pending = (
            self.thermostat,
            ThermostatState.STANDBY if standby else COMMAND_TO_STATE[mode],
            encode_temperature(temperature) if temperature is not None else None,
            hold_until,
        )
        try:
            if standby:
                await self.coordinator.api.set_standby(self._serial_number)
            else:
                await self.coordinator.api.set_schedule_mode(
                    self._serial_number,
                    mode,
                    temperature=temperature,
                    hold_until=hold_until,
                )
        except (NuHeatPermissionError, NuHeatRateLimitError) as err:
            if err.write_applied:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="write_unconfirmed"
                ) from err
            self._pending = previous
            if isinstance(err, NuHeatRateLimitError):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="rate_limited",
                    translation_placeholders={"seconds": str(ceil(err.remaining))},
                ) from err
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="permission_denied"
            ) from err
        except NuHeatAuthError as err:
            if entry := self.coordinator.config_entry:
                entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="authorization_expired"
            ) from err
        except (NuHeatApiError, NuHeatDataError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="request_failed"
            ) from err
        finally:
            if not self._unloading and self._pending is not None:
                await self.coordinator.async_request_refresh()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (temperature := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is None:
            return
        requested_mode = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if requested_mode is HVACMode.OFF:
            await self.async_turn_off()
            return
        if requested_mode is HVACMode.HEAT:
            await self._async_command(ScheduleMode.PERMANENT_HOLD, temperature)
            return

        sample = self._confirmed_sample()
        mode = SETPOINT_MODE.get(sample.state)
        if requested_mode is HVACMode.AUTO and sample.state in (
            ThermostatState.MANUAL,
            ThermostatState.STANDBY,
        ):
            mode = ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE
        if mode is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unsupported_state",
                translation_placeholders={"state": sample.state},
            )
        hold_until = (
            sample.hold_until if sample.state is ThermostatState.TIMED_HOLD else None
        )
        await self._async_command(mode, temperature, hold_until)

    async def _async_set_mode(self, mode: ScheduleMode) -> None:
        if mode is ScheduleMode.AUTO:
            await self._async_command(mode)
            return
        temperature = self._confirmed_sample().target_temperature
        if (
            temperature is None
            or not DEFAULT_MIN_TEMP <= temperature <= DEFAULT_MAX_TEMP
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="target_temperature_required"
            )
        await self._async_command(mode, temperature)

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode is HVACMode.OFF:
            await self.async_turn_off()
        else:
            await self._async_set_mode(
                ScheduleMode.AUTO
                if hvac_mode is HVACMode.AUTO
                else ScheduleMode.PERMANENT_HOLD
            )

    @override
    async def async_turn_off(self) -> None:
        """Enter frost-protected Standby."""
        await self._async_command(ScheduleMode.MANUAL, standby=True)

    @override
    async def async_turn_on(self) -> None:
        """Resume the schedule."""
        await self._async_command(ScheduleMode.AUTO)

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._async_set_mode(PRESET_TO_COMMAND[preset_mode])

    @property
    @override
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._serial_number)},
            serial_number=self._serial_number,
            name=self.thermostat.name or self._serial_number,
            manufacturer="Chemelex / NuHeat",
            suggested_area=self.thermostat.name,
        )
