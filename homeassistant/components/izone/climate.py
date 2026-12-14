"""Support for the iZone HVAC."""

from collections.abc import Mapping
import logging
import math
from typing import TYPE_CHECKING, Any, override

from pizone import Controller, Zone

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_TOP,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import PRECISION_HALVES, PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.temperature import display_temp as show_temp

from .const import DOMAIN
from .coordinator import IZoneConfigEntry, IZoneCoordinator
from .entity import IZoneCoordinatorEntity, zone_device_info
from .services import IZoneService, async_create_deprecated_airflow_issue

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

_IZONE_FAN_TO_HA = {
    Controller.Fan.LOW: FAN_LOW,
    Controller.Fan.MED: FAN_MEDIUM,
    Controller.Fan.HIGH: FAN_HIGH,
    Controller.Fan.TOP: FAN_TOP,
    Controller.Fan.AUTO: FAN_AUTO,
}

ATTR_CONTROL_ZONE_SOURCE = "control_zone_source"


def _normalize_setpoint(temp: float) -> float:
    """Snap a setpoint to the bridge's 0.5 °C step, rejecting off-step values."""
    # The climate service only enforces min/max, not the step. Unit conversion
    # leaves float noise (74.3 °F -> 23.499999999999996 °C), so allow a tolerance.
    rounded = round(temp / PRECISION_HALVES) * PRECISION_HALVES
    if not math.isclose(temp, rounded, abs_tol=1e-6):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_temperature_step",
            translation_placeholders={"value": f"{temp:g}"},
        )
    return rounded


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IZoneConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up climate entities from the entry coordinator."""
    coordinator = entry.runtime_data
    controller_device = ControllerDevice(coordinator)
    async_add_entities([controller_device, *controller_device.zones.values()])


class ControllerDevice(IZoneCoordinatorEntity, ClimateEntity):
    """Representation of iZone Controller."""

    _attr_precision = PRECISION_TENTHS
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_has_entity_name = True
    _attr_name = None
    _attr_target_temperature_step = 0.5

    def __init__(self, coordinator: IZoneCoordinator) -> None:
        """Initialise ControllerDevice."""
        super().__init__(coordinator)
        controller = coordinator.controller
        self._unknown_fan_logged = False
        self._unknown_mode_logged = False
        self._unexpected_control_zone_logged = False

        self._attr_supported_features = (
            ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.TURN_ON
        )

        self._state_to_pizone = {
            HVACMode.COOL: Controller.Mode.COOL,
            HVACMode.HEAT: Controller.Mode.HEAT,
            HVACMode.HEAT_COOL: Controller.Mode.AUTO,
            HVACMode.FAN_ONLY: Controller.Mode.VENT,
            HVACMode.DRY: Controller.Mode.DRY,
        }
        if controller.free_air_enabled:
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE

        self._fan_to_pizone = {}
        for fan in controller.fan_modes:
            self._fan_to_pizone[_IZONE_FAN_TO_HA[fan]] = fan

        self._attr_unique_id = controller.device_uid
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, controller.device_uid)},
            manufacturer="IZone",
            model=controller.sys_type,
            name=f"iZone Controller {controller.device_uid}",
        )

        # Create the zones
        self.zones = {}
        for zone in controller.zones:
            self.zones[zone] = ZoneDevice(coordinator, self, zone)

    @property
    @override
    def supported_features(self) -> ClimateEntityFeature:
        """Return supported features.

        TARGET_TEMPERATURE follows live ownership: writable only when the
        controller owns the unit target (return-air / unit CTS). When a zone
        owns control, omit it so a late set cannot race onto the wrong zone.
        """
        features = self._attr_supported_features
        if self.controller.control_setpoint_owner is self.controller:
            return features | ClimateEntityFeature.TARGET_TEMPERATURE
        return features

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the optional state attributes."""
        data: dict[str, Any] = {
            "supply_temperature": show_temp(
                self.hass,
                self.supply_temperature,
                self.native_temperature_unit,
                self.precision,
            ),
            "temp_setpoint": show_temp(
                self.hass,
                self.controller.temp_setpoint,
                self.native_temperature_unit,
                PRECISION_HALVES,
            ),
            "control_zone": self.controller.zone_ctrl,
            "control_zone_name": self.control_zone_name,
            # Feature ClimateEntityFeature.TARGET_TEMPERATURE controls both displaying
            # target temp & setting it as the feature is turned off for zone control,
            # report target temp as extra state attribute
            "control_zone_setpoint": show_temp(
                self.hass,
                self.control_zone_setpoint,
                self.native_temperature_unit,
                PRECISION_HALVES,
            ),
        }
        # Same idea as person.source: which zone climate is driving the unit.
        if (source := self.control_zone_source) is not None:
            data[ATTR_CONTROL_ZONE_SOURCE] = source
        return data

    @property
    def control_zone_source(self) -> str | None:
        """Return the zone climate entity_id driving the unit, if any.

        Omitted when the controller owns control (unit return-air sensor) or
        when no matching zone owner exists.
        """
        owner = self.controller.control_setpoint_owner
        if not isinstance(owner, Zone):
            return None
        zone_device = self.zones.get(owner)
        if zone_device is None:
            return None
        if TYPE_CHECKING:
            assert zone_device.unique_id is not None
        # A zone disabled at load never sees registry renames on its entity_id.
        return er.async_get(self.hass).async_get_entity_id(
            CLIMATE_DOMAIN, DOMAIN, zone_device.unique_id
        )

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return current operation ie. heat, cool, idle."""
        if not self.controller.is_on:
            return HVACMode.OFF
        try:
            mode = self.controller.mode
        except ValueError as err:
            if not self._unknown_mode_logged:
                _LOGGER.warning(
                    "Unknown SysMode from iZone controller %s (%s); "
                    "HVAC mode unavailable. Please open an issue at "
                    "https://github.com/home-assistant/core/issues "
                    "and attach diagnostics",
                    self.controller.device_uid,
                    err,
                )
                self._unknown_mode_logged = True
            return None
        if mode is Controller.Mode.FREE_AIR:
            return HVACMode.FAN_ONLY
        for key, value in self._state_to_pizone.items():
            if value is mode:
                return key
        raise RuntimeError("Should be unreachable")

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available operation modes."""
        if self.controller.free_air:
            return [HVACMode.OFF, HVACMode.FAN_ONLY]
        return [HVACMode.OFF, *self._state_to_pizone]

    @property
    @override
    def preset_mode(self) -> str:
        """Eco mode is external air."""
        return PRESET_ECO if self.controller.free_air else PRESET_NONE

    @property
    @override
    def preset_modes(self) -> list[str]:
        """Available preset modes, normal or eco."""
        if self.controller.free_air_enabled:
            return [PRESET_NONE, PRESET_ECO]
        return [PRESET_NONE]

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature.

        Follows the active control zone's room sensor when an AUTO zone owns
        control; otherwise the unit return-air (or supply in free air / eco).

        A non-climate (CONST/OPCL) control zone, or an AUTO zone without a
        room reading, is unexpected device behaviour — report unknown and log
        once so it can be investigated.
        """
        if self.controller.free_air:
            return self.controller.temp_supply
        owner = self.controller.control_setpoint_owner
        if isinstance(owner, Zone):
            if owner.type is Zone.Type.AUTO and owner.temp_current is not None:
                return owner.temp_current
            if not self._unexpected_control_zone_logged:
                _LOGGER.warning(
                    "Unexpected iZone control zone on controller %s: "
                    "zone index %s type %s temp %s; current temperature "
                    "unavailable. The bridge is not expected to select a "
                    "non-climate zone (or an AUTO zone without a room sensor) "
                    "as CtrlZone. Please open an issue at "
                    "https://github.com/home-assistant/core/issues "
                    "and attach diagnostics",
                    self.controller.device_uid,
                    owner.index,
                    owner.type.value,
                    owner.temp_current,
                )
                self._unexpected_control_zone_logged = True
            return None
        return self.controller.temp_return

    def _active_control_zone(self) -> Zone | None:
        """Return the pizone zone currently driving the unit, if any."""
        if self.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE:
            return None
        owner = self.controller.control_setpoint_owner
        return owner if isinstance(owner, Zone) else None

    @property
    def control_zone_name(self) -> str | None:
        """Return the zone that currently controls the AC unit.

        Only relevant if target temp not set by controller.
        """
        zone = self._active_control_zone()
        if zone is None:
            return None
        return zone.name

    @property
    def control_zone_setpoint(self) -> float | None:
        """Return the temperature setpoint of the controlling zone.

        Only relevant if target temp not set by controller.
        """
        if self.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE:
            return None
        return self.controller.control_setpoint

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach.

        Either from control zone or master unit.
        """
        if self.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE:
            return self.controller.temp_setpoint
        return self.controller.control_setpoint

    @property
    def supply_temperature(self) -> float | None:
        """Return the current supply, or in duct, temperature."""
        return self.controller.temp_supply

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        try:
            return _IZONE_FAN_TO_HA[self.controller.fan]
        except ValueError as err:
            if not self._unknown_fan_logged:
                _LOGGER.warning(
                    "Unknown SysFan from iZone controller %s (%s); "
                    "reporting fan_mode unknown. Please open an issue at "
                    "https://github.com/home-assistant/core/issues "
                    "and attach diagnostics",
                    self.controller.device_uid,
                    err,
                )
                self._unknown_fan_logged = True
            # Display-only; omit from fan_modes so it cannot be selected.
            return "unknown"

    @property
    @override
    def fan_modes(self) -> list[str] | None:
        """Return the list of available fan modes."""
        return list(self._fan_to_pizone)

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return self.controller.temp_min

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return self.controller.temp_max

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        temp = _normalize_setpoint(kwargs[ClimateServiceArgument.TEMPERATURE])
        hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if hvac_mode is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)
            await self.async_set_hvac_mode(hvac_mode)
        await self._async_run_and_update(self.controller.set_temp_setpoint(temp))

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        fan = self._fan_to_pizone[fan_mode]
        await self._async_run_and_update(self.controller.set_fan(fan))

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target operation mode."""
        if hvac_mode == HVACMode.OFF:
            await self._async_run_and_update(self.controller.set_on(False))
            return
        if not self.controller.is_on:
            await self._async_run_and_update(self.controller.set_on(True))
        if self.controller.free_air:
            return
        mode = self._state_to_pizone[hvac_mode]
        await self._async_run_and_update(self.controller.set_mode(mode))

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode."""
        await self._async_run_and_update(
            self.controller.set_free_air(preset_mode == PRESET_ECO)
        )

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        await self._async_run_and_update(self.controller.set_on(True))

    async def async_set_airflow_min(self, airflow: int) -> None:
        """Reject airflow minimum, which only applies to zones."""
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="airflow_zone_only"
        )

    async def async_set_airflow_max(self, airflow: int) -> None:
        """Reject airflow maximum, which only applies to zones."""
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="airflow_zone_only"
        )


class ZoneDevice(IZoneCoordinatorEntity, ClimateEntity):
    """Representation of iZone Zone."""

    _attr_precision = PRECISION_TENTHS
    _attr_has_entity_name = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_supported_features = (
        ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
    )

    def __init__(
        self,
        coordinator: IZoneCoordinator,
        controller_entity: ControllerDevice,
        zone: Zone,
    ) -> None:
        """Initialise ZoneDevice."""
        super().__init__(coordinator)
        self._zone = zone

        if zone.type is not Zone.Type.AUTO:
            self._state_to_pizone = {
                HVACMode.OFF: Zone.Mode.CLOSE,
                HVACMode.FAN_ONLY: Zone.Mode.OPEN,
            }
        else:
            self._state_to_pizone = {
                HVACMode.OFF: Zone.Mode.CLOSE,
                HVACMode.FAN_ONLY: Zone.Mode.OPEN,
                HVACMode.HEAT_COOL: Zone.Mode.AUTO,
            }
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE
        self._attr_unique_id = f"{controller_entity.unique_id}_z{zone.index + 1}"
        self._attr_device_info = zone_device_info(coordinator, zone)

    @property
    @override
    def supported_features(self) -> ClimateEntityFeature:
        """Return the list of supported features."""
        if self._zone.mode is Zone.Mode.AUTO:
            return self._attr_supported_features
        return self._attr_supported_features & ~ClimateEntityFeature.TARGET_TEMPERATURE

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return current operation ie. heat, cool, idle."""
        mode = self._zone.mode
        for key, value in self._state_to_pizone.items():
            if value is mode:
                return key
        return None

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available operation modes."""
        return list(self._state_to_pizone)

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._zone.temp_current

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        if self._zone.type is not Zone.Type.AUTO:
            return None
        return self._zone.temp_setpoint

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return self.controller.temp_min

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return self.controller.temp_max

    @property
    def airflow_min(self) -> int:
        """Return the minimum air flow."""
        return self._zone.airflow_min

    @property
    def airflow_max(self) -> int:
        """Return the maximum air flow."""
        return self._zone.airflow_max

    async def async_set_airflow_min(self, airflow: int) -> None:
        """Set new airflow minimum."""
        async_create_deprecated_airflow_issue(self.hass, IZoneService.AIRFLOW_MIN)
        await self._async_run_and_update(self._zone.set_airflow_min(airflow))

    async def async_set_airflow_max(self, airflow: int) -> None:
        """Set new airflow maximum."""
        async_create_deprecated_airflow_issue(self.hass, IZoneService.AIRFLOW_MAX)
        await self._async_run_and_update(self._zone.set_airflow_max(airflow))

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        temp = _normalize_setpoint(kwargs[ClimateServiceArgument.TEMPERATURE])
        hvac_mode: HVACMode | None = kwargs.get(ClimateServiceArgument.HVAC_MODE)
        if hvac_mode is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)
        # Setting the temperature also selects auto, so any other mode goes last.
        await self._async_run_and_update(self._zone.set_temp_setpoint(temp))
        if hvac_mode not in (None, HVACMode.HEAT_COOL):
            await self.async_set_hvac_mode(hvac_mode)

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target operation mode."""
        mode = self._state_to_pizone[hvac_mode]
        await self._async_run_and_update(self._zone.set_mode(mode))

    @override
    async def async_turn_on(self) -> None:
        """Turn device on (open zone)."""
        if self._zone.type is Zone.Type.AUTO:
            await self._async_run_and_update(self._zone.set_mode(Zone.Mode.AUTO))
        else:
            await self._async_run_and_update(self._zone.set_mode(Zone.Mode.OPEN))

    @override
    async def async_turn_off(self) -> None:
        """Turn device off (close zone)."""
        await self._async_run_and_update(self._zone.set_mode(Zone.Mode.CLOSE))

    @property
    def zone_index(self) -> int:
        """Return the zone index for matching to CtrlZone."""
        return self._zone.index

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the optional state attributes."""
        return {
            "airflow_max": self._zone.airflow_max,
            "airflow_min": self._zone.airflow_min,
            "zone_index": self.zone_index,
        }
