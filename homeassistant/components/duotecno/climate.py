"""Support for Duotecno climate devices."""

from typing import Any, Final, override

from duotecno.unit import SensUnit

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity

from . import DuotecnoConfigEntry
from .const import DOMAIN
from .entity import DuotecnoEntity, api_call

# What the thermostat is doing right now (SensUnit state).
STATE_HEATING: Final = 1
STATE_COOLING: Final = 2
ACTIVE_MODES: Final = {STATE_HEATING: HVACMode.HEAT, STATE_COOLING: HVACMode.COOL}

PRESETMODES: Final = {"sun": 0, "half_sun": 1, "moon": 2, "half_moon": 3}
PRESETMODES_REVERSE: Final = {value: key for key, value in PRESETMODES.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DuotecnoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Duotecno climate based on config_entry."""
    async_add_entities(
        DuotecnoClimate(channel)
        for channel in entry.runtime_data.get_units(["SensUnit"])
    )


class DuotecnoClimate(DuotecnoEntity, ClimateEntity, RestoreEntity):
    """Representation of a Duotecno climate entity."""

    _unit: SensUnit
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_preset_modes = list(PRESETMODES)
    _attr_translation_key = "duotecno"

    # A thermostat only offers cooling once it has shown that it cools.
    _can_cool = False
    # Mode shown while switched on but idle: the last active one.
    _last_active_mode = HVACMode.HEAT

    @override
    async def async_added_to_hass(self) -> None:
        """Restore what an idle thermostat can't tell after a restart."""
        if (extra_data := await self.async_get_last_extra_data()) is not None:
            data = extra_data.as_dict()
            self._can_cool = data["can_cool"]
            self._last_active_mode = HVACMode(data["last_active_mode"])
        self._remember_mode()
        await super().async_added_to_hass()

    @override
    async def _on_update(self) -> None:
        """Remember the mode before the new state is written."""
        self._remember_mode()
        await super()._on_update()

    def _remember_mode(self) -> None:
        """Remember whether the unit cools, and its last heat or cool mode."""
        states = (self._unit.get_state(), self._working_mode())
        if STATE_COOLING in states:
            self._can_cool = True
        for state in states:
            if state in ACTIVE_MODES:
                self._last_active_mode = ACTIVE_MODES[state]
                break

    @property
    @override
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Return whether the thermostat cools and its last active mode."""
        return RestoredExtraData(
            {"can_cool": self._can_cool, "last_active_mode": self._last_active_mode}
        )

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Get the current temperature."""
        return self._unit.get_cur_temp()

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Get the target temperature."""
        return self._unit.get_target_temp()

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return off and heat, and cool once the unit has shown it cools."""
        if self._can_cool:
            return [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL]
        return [HVACMode.OFF, HVACMode.HEAT]

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return off only when switched off, not while the thermostat idles."""
        if not self._unit.is_control_on():
            return HVACMode.OFF
        return self._last_active_mode

    def _working_mode(self) -> int:
        """Return whether the thermostat is set to heat (1) or cool (2), if known."""
        return int(self._unit.get_working_mode() or 0)

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return what the thermostat is doing right now."""
        if not self._unit.is_control_on():
            return HVACAction.OFF
        return {
            STATE_HEATING: HVACAction.HEATING,
            STATE_COOLING: HVACAction.COOLING,
        }.get(self._unit.get_state(), HVACAction.IDLE)

    @property
    @override
    def preset_mode(self) -> str:
        """Get the preset mode."""
        return PRESETMODES_REVERSE[self._unit.get_preset()]

    @api_call
    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperatures."""
        if (temp := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is None:
            return
        await self._unit.set_temp(temp)

    @api_call
    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode."""
        await self._unit.set_preset(PRESETMODES[preset_mode])

    @api_call
    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Switch the thermostat on or off; heat or cool follows the unit."""
        if hvac_mode == HVACMode.OFF:
            await self._unit.turn_off()
            return
        if hvac_mode != self._last_active_mode:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="hvac_mode_on_thermostat",
                translation_placeholders={"hvac_mode": self._last_active_mode},
            )
        await self._unit.turn_on()

    @api_call
    @override
    async def async_turn_on(self) -> None:
        """Switch the thermostat on in the mode it is set to."""
        await self._unit.turn_on()

    @api_call
    @override
    async def async_turn_off(self) -> None:
        """Switch the thermostat off."""
        await self._unit.turn_off()
