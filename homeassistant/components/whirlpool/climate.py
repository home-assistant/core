"""Platform for climate integration."""

from typing import Any, override

from whirlpool.aircon import Aircon, FanSpeed as AirconFanSpeed, Mode as AirconMode

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_OFF,
    SWING_HORIZONTAL,
    SWING_OFF,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .const import DOMAIN
from .entity import WhirlpoolEntity

PARALLEL_UPDATES = 1

AIRCON_MODE_MAP = {
    AirconMode.Cool: HVACMode.COOL,
    AirconMode.Heat: HVACMode.HEAT,
    AirconMode.Fan: HVACMode.FAN_ONLY,
}

HVAC_MODE_TO_AIRCON_MODE = {v: k for k, v in AIRCON_MODE_MAP.items()}

AIRCON_FANSPEED_MAP = {
    AirconFanSpeed.Off: FAN_OFF,
    AirconFanSpeed.Auto: FAN_AUTO,
    AirconFanSpeed.Low: FAN_LOW,
    AirconFanSpeed.Medium: FAN_MEDIUM,
    AirconFanSpeed.High: FAN_HIGH,
}

FAN_MODE_TO_AIRCON_FANSPEED = {v: k for k, v in AIRCON_FANSPEED_MAP.items()}

SUPPORTED_MAX_TEMP = 30
SUPPORTED_MIN_TEMP = 16
SUPPORTED_SWING_MODES = [SWING_HORIZONTAL, SWING_OFF]
SUPPORTED_TARGET_TEMPERATURE_STEP = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entry."""
    appliances_manager = config_entry.runtime_data
    async_add_entities(AirConEntity(aircon) for aircon in appliances_manager.aircons)


class AirConEntity(WhirlpoolEntity, ClimateEntity):
    """Representation of an air conditioner."""

    _appliance: Aircon

    _attr_name = None
    _attr_fan_modes = [*FAN_MODE_TO_AIRCON_FANSPEED.keys()]
    _attr_max_temp = SUPPORTED_MAX_TEMP
    _attr_min_temp = SUPPORTED_MIN_TEMP
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_swing_modes = SUPPORTED_SWING_MODES
    _attr_target_temperature_step = SUPPORTED_TARGET_TEMPERATURE_STEP
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, appliance: Aircon) -> None:
        """Initialize the air conditioner with its available HVAC modes."""
        super().__init__(appliance)
        self._attr_hvac_modes = [HVACMode.OFF, *HVAC_MODE_TO_AIRCON_MODE]
        # Older SDK versions can select 6th Sense but cannot verify model support.
        if hasattr(appliance, "get_supported_modes") and AirconMode.SixthSense in (
            appliance.get_supported_modes() or set()
        ):
            self._attr_hvac_modes.append(HVACMode.AUTO)

    @property
    def _sixth_sense_selected(self) -> bool:
        """Return whether 6th Sense is selected, independent of power state."""
        return (
            HVACMode.AUTO in self.hvac_modes
            and self._appliance.get_sixthsense_mode() is True
        )

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._appliance.get_current_temp()

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        if self._sixth_sense_selected:
            return None
        return self._appliance.get_temp()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature and optional HVAC mode."""
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)
        if hvac_mode == HVACMode.AUTO or (
            hvac_mode in (None, HVACMode.OFF) and self._sixth_sense_selected
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="sixth_sense_temperature"
            )
        await self._async_set_mode_and_temperature(
            hvac_mode, kwargs[ClimateServiceArgument.TEMPERATURE]
        )

    @property
    @override
    def current_humidity(self) -> int | None:
        """Return the current humidity."""
        return self._appliance.get_current_humidity()

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the selected HVAC mode."""
        if (power_on := self._appliance.get_power_on()) is None:
            return None
        if not power_on:
            return HVACMode.OFF

        # In 6th Sense, get_mode reports the cycle chosen by the appliance.
        if self._sixth_sense_selected:
            return HVACMode.AUTO

        if (mode := self._appliance.get_mode()) is None:
            return None
        return AIRCON_MODE_MAP.get(mode)

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode."""
        await self._async_set_mode_and_temperature(hvac_mode, None)

    async def _async_set_mode_and_temperature(
        self, hvac_mode: HVACMode | None, temperature: float | None
    ) -> None:
        """Apply the requested settings before turning on the air conditioner."""
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        elif hvac_mode is not None:
            mode = (
                AirconMode.SixthSense
                if hvac_mode == HVACMode.AUTO
                else HVAC_MODE_TO_AIRCON_MODE[hvac_mode]
            )
            AirConEntity._check_service_request(await self._appliance.set_mode(mode))

        if temperature is not None:
            AirConEntity._check_service_request(
                await self._appliance.set_temp(temperature)
            )

        if hvac_mode not in (None, HVACMode.OFF) and not self._appliance.get_power_on():
            await self.async_turn_on()

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        if (fanspeed := self._appliance.get_fanspeed()) is None:
            return None
        return AIRCON_FANSPEED_MAP.get(fanspeed)

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        fanspeed = FAN_MODE_TO_AIRCON_FANSPEED[fan_mode]
        AirConEntity._check_service_request(
            await self._appliance.set_fanspeed(fanspeed)
        )

    @property
    @override
    def swing_mode(self) -> str | None:
        """Return the swing setting."""
        if (swing := self._appliance.get_h_louver_swing()) is None:
            return None
        return SWING_HORIZONTAL if swing else SWING_OFF

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set swing mode."""
        AirConEntity._check_service_request(
            await self._appliance.set_h_louver_swing(swing_mode == SWING_HORIZONTAL)
        )

    @override
    async def async_turn_on(self) -> None:
        """Turn device on."""
        AirConEntity._check_service_request(await self._appliance.set_power_on(True))

    @override
    async def async_turn_off(self) -> None:
        """Turn device off."""
        AirConEntity._check_service_request(await self._appliance.set_power_on(False))
