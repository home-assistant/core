"""Viessmann ViCare climate device."""

from collections.abc import Callable
from contextlib import suppress
from datetime import date
import logging
from typing import Any, override

from PyViCare.PyViCareHeatingDevice import HeatingCircuit as PyViCareHeatingCircuit
from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareNotSupportedFeatureError,
)

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import PRECISION_TENTHS, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, HOLIDAY_PROGRAM_AT_HOME
from .entity import ViCareEntity
from .types import HeatingProgram, ViCareConfigEntry, ViCareDevice
from .utils import VICARE_API_ERRORS, get_burners, get_circuits, get_compressors

_LOGGER = logging.getLogger(__name__)


VICARE_MODE_DHW = "dhw"
VICARE_MODE_COOLING = "cooling"
VICARE_MODE_HEATING = "heating"
VICARE_MODE_HEATINGCOOLING = "heatingCooling"
VICARE_MODE_DHWANDHEATING = "dhwAndHeating"
VICARE_MODE_DHWANDHEATINGCOOLING = "dhwAndHeatingCooling"
VICARE_MODE_FORCEDREDUCED = "forcedReduced"
VICARE_MODE_FORCEDNORMAL = "forcedNormal"
VICARE_MODE_OFF = "standby"

VICARE_HOLD_MODE_AWAY = "away"
VICARE_HOLD_MODE_HOME = "home"
VICARE_HOLD_MODE_OFF = "off"

VICARE_TEMP_HEATING_MIN = 3
VICARE_TEMP_HEATING_MAX = 60

# Setting a mode picks the first supported key, so standby has to come first.
VICARE_TO_HA_HVAC_HEATING: dict[str, HVACMode] = {
    VICARE_MODE_OFF: HVACMode.OFF,
    VICARE_MODE_DHW: HVACMode.OFF,
    VICARE_MODE_FORCEDREDUCED: HVACMode.OFF,
    VICARE_MODE_DHWANDHEATINGCOOLING: HVACMode.AUTO,
    VICARE_MODE_DHWANDHEATING: HVACMode.AUTO,
    VICARE_MODE_HEATINGCOOLING: HVACMode.AUTO,
    VICARE_MODE_HEATING: HVACMode.AUTO,
    VICARE_MODE_COOLING: HVACMode.COOL,
    VICARE_MODE_FORCEDNORMAL: HVACMode.HEAT,
}

CHANGABLE_HEATING_PROGRAMS = [
    HeatingProgram.COMFORT,
    HeatingProgram.COMFORT_HEATING,
    HeatingProgram.ECO,
]


def _build_entities(
    device_list: list[ViCareDevice],
) -> list[ViCareClimate]:
    """Create ViCare climate entities for a device."""
    return [
        ViCareClimate(
            device,
            circuit,
        )
        for device in device_list
        for circuit in get_circuits(device.api)
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ViCareConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the ViCare climate platform."""

    async_add_entities(
        await hass.async_add_executor_job(
            _build_entities,
            config_entry.runtime_data.devices,
        )
    )


class ViCareClimate(ViCareEntity, ClimateEntity):
    """Representation of the ViCare heating climate device."""

    _attr_precision = PRECISION_TENTHS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = VICARE_TEMP_HEATING_MIN
    _attr_max_temp = VICARE_TEMP_HEATING_MAX
    _attr_target_temperature_step: float = PRECISION_WHOLE
    _attr_translation_key = "heating"
    _current_action: HVACAction | None = None
    _current_mode: str | None = None
    _current_program: str | None = None

    def __init__(
        self,
        device: ViCareDevice,
        circuit: PyViCareHeatingCircuit,
    ) -> None:
        """Initialize the climate device."""
        super().__init__(self._attr_translation_key, device, circuit)
        self._device = device.api
        self._attributes: dict[str, Any] = {}
        self._attributes["vicare_programs"] = self._api.getPrograms()
        self._attr_preset_modes = [
            preset
            for heating_program in self._attributes["vicare_programs"]
            if (preset := HeatingProgram.to_ha_preset(heating_program)) is not None
        ]

    def update(self) -> None:
        """Let HA know there has been an update from the ViCare API."""
        with self.vicare_api_handler():
            _room_temperature = None
            with suppress(PyViCareNotSupportedFeatureError):
                self._attributes["room_temperature"] = _room_temperature = (
                    self._api.getRoomTemperature()
                )

            _supply_temperature = None
            with suppress(PyViCareNotSupportedFeatureError):
                _supply_temperature = self._api.getSupplyTemperature()

            if _room_temperature is not None:
                self._attr_native_current_temperature = _room_temperature
            elif _supply_temperature is not None:
                self._attr_native_current_temperature = _supply_temperature
            else:
                self._attr_native_current_temperature = None

            with suppress(PyViCareNotSupportedFeatureError):
                self._attributes["active_vicare_program"] = self._current_program = (
                    self._api.getActiveProgram()
                )

            with suppress(PyViCareNotSupportedFeatureError):
                self._attr_native_target_temperature = (
                    self._api.getActiveProgramTemperature()
                )

            stepping: float | None = None
            with suppress(PyViCareNotSupportedFeatureError):
                stepping = self._api.getActiveProgramStepping()
            self._attr_target_temperature_step = (
                stepping if stepping is not None else PRECISION_WHOLE
            )

            with suppress(PyViCareNotSupportedFeatureError):
                self._attributes["active_vicare_mode"] = self._current_mode = (
                    self._api.getActiveMode()
                )

            with suppress(PyViCareNotSupportedFeatureError):
                self._attributes["heating_curve_slope"] = (
                    self._api.getHeatingCurveSlope()
                )

            with suppress(PyViCareNotSupportedFeatureError):
                self._attributes["heating_curve_shift"] = (
                    self._api.getHeatingCurveShift()
                )

            with suppress(PyViCareNotSupportedFeatureError):
                self._attributes["vicare_modes"] = self._api.getModes()

            # Resolve the current hvac action from the underlying heat
            # source. Burners (boilers) only heat; compressors (heat pumps)
            # expose a `phase` ("heating" / "cooling" / "off" / ...) on top
            # of the active flag. Collect per-source flags first, then map
            # to a single HVACAction so the result is independent of
            # iteration order: cooling takes precedence over heating, which
            # takes precedence over idle.
            heating_active = False
            cooling_active = False
            with suppress(PyViCareNotSupportedFeatureError):
                for burner in get_burners(self._device):
                    if burner.getActive():
                        heating_active = True

            with suppress(PyViCareNotSupportedFeatureError):
                for compressor in get_compressors(self._device):
                    if not compressor.getActive():
                        continue
                    phase = None
                    with suppress(PyViCareNotSupportedFeatureError):
                        phase = compressor.getPhase()
                    # Devices do not agree on how to spell the phase, and
                    # some do not expose one at all, so a running compressor
                    # heats unless it says it is cooling.
                    if phase == "cooling":
                        cooling_active = True
                    else:
                        heating_active = True

            if cooling_active:
                self._current_action = HVACAction.COOLING
            elif heating_active:
                self._current_action = HVACAction.HEATING
            else:
                self._current_action = HVACAction.IDLE

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return current hvac mode."""
        if self._current_mode is None:
            return None
        return VICARE_TO_HA_HVAC_HEATING.get(self._current_mode)

    @override
    def set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set a new hvac mode on the ViCare API."""
        if "vicare_modes" not in self._attributes:
            raise ValueError("Cannot set hvac mode when vicare_modes are not known")

        vicare_mode = self.vicare_mode_from_hvac_mode(hvac_mode)
        if vicare_mode is None:
            raise ValueError(f"Cannot set invalid hvac mode: {hvac_mode}")

        _LOGGER.debug("Setting hvac mode to %s / %s", hvac_mode, vicare_mode)
        self._api.setMode(vicare_mode)

    def vicare_mode_from_hvac_mode(self, hvac_mode) -> str | None:
        """Return the corresponding vicare mode for an hvac_mode."""
        if "vicare_modes" not in self._attributes:
            return None

        supported_modes = self._attributes["vicare_modes"]
        for key, value in VICARE_TO_HA_HVAC_HEATING.items():
            if key in supported_modes and value == hvac_mode:
                return key
        return None

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available hvac modes."""
        if "vicare_modes" not in self._attributes:
            return []

        supported_modes = self._attributes["vicare_modes"]
        hvac_modes = []
        for key, value in VICARE_TO_HA_HVAC_HEATING.items():
            if value in hvac_modes:
                continue
            if key in supported_modes:
                hvac_modes.append(value)
        return hvac_modes

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return the current hvac action."""
        return self._current_action or HVACAction.IDLE

    @override
    def set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperatures."""
        if (temp := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is not None:
            self._api.setProgramTemperature(self._current_program, temp)
            self._attr_native_target_temperature = temp

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current preset mode, e.g., home, away, temp."""
        if self._current_program is None:
            return None
        return HeatingProgram.to_ha_preset(self._current_program)

    @override
    def set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode and deactivate any existing programs."""
        target_program = HeatingProgram.from_ha_preset(
            preset_mode, self._attributes["vicare_programs"]
        )
        if target_program is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="program_unknown",
                translation_placeholders={
                    "preset": preset_mode,
                },
            )

        # Normal and reduced follow the schedule and have no activate command;
        # selecting them only works to end an active comfort or eco program.
        if (
            target_program not in CHANGABLE_HEATING_PROGRAMS
            and self._current_program not in CHANGABLE_HEATING_PROGRAMS
            and target_program != self._current_program
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="program_not_selectable",
                translation_placeholders={
                    "preset": preset_mode,
                },
            )

        _LOGGER.debug("Current preset %s", self._current_program)
        if (
            self._current_program
            and self._current_program in CHANGABLE_HEATING_PROGRAMS
        ):
            _LOGGER.debug("deactivating %s", self._current_program)
            try:
                self._api.deactivateProgram(self._current_program)
            except PyViCareCommandError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="program_not_deactivated",
                    translation_placeholders={
                        "program": self._current_program,
                    },
                ) from err

        _LOGGER.debug("Setting preset to %s / %s", preset_mode, target_program)
        if target_program in CHANGABLE_HEATING_PROGRAMS:
            _LOGGER.debug("activating %s", target_program)
            try:
                self._api.activateProgram(target_program)
            except PyViCareCommandError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="program_not_activated",
                    translation_placeholders={
                        "program": target_program,
                    },
                ) from err

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show Device Attributes."""
        return self._attributes

    def set_vicare_mode(self, vicare_mode) -> None:
        """Service function to set vicare modes directly."""
        if vicare_mode not in self._attributes["vicare_modes"]:
            raise ValueError(f"Cannot set invalid vicare mode: {vicare_mode}.")

        self._api.setMode(vicare_mode)

    def _holiday_commands(
        self, program: str
    ) -> tuple[Callable[[str, str], Any], Callable[[], Any]]:
        """Return the schedule and cancel commands of a holiday program."""
        device = self._device
        try:
            if program == HOLIDAY_PROGRAM_AT_HOME:
                device.getHolidayAtHomeActive()
                return device.scheduleHolidayAtHome, device.unscheduleHolidayAtHome
            device.getHolidayActive()
        except PyViCareNotSupportedFeatureError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="holiday_not_supported",
                translation_placeholders={"program": program},
            ) from err
        except VICARE_API_ERRORS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err
        return device.scheduleHoliday, device.unscheduleHoliday

    def schedule_holiday(self, program: str, start_date: date, end_date: date) -> None:
        """Schedule a holiday program, which applies to the whole device."""
        if end_date < start_date:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="holiday_end_before_start",
            )
        schedule, _ = self._holiday_commands(program)
        try:
            schedule(start_date.isoformat(), end_date.isoformat())
        except PyViCareCommandError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="holiday_not_scheduled",
                translation_placeholders={"error": err.message},
            ) from err
        except VICARE_API_ERRORS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err

    def cancel_holiday(self, program: str) -> None:
        """Cancel a scheduled or running holiday program."""
        _, cancel = self._holiday_commands(program)
        try:
            cancel()
        except PyViCareCommandError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="holiday_not_cancelled",
                translation_placeholders={"error": err.message},
            ) from err
        except VICARE_API_ERRORS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err
