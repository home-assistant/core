"""Light platform for the Whirlpool Appliances integration."""

from typing import Any, override

from whirlpool.microwave import HoodLightLevel, Microwave
from whirlpool.oven import Cavity as OvenCavity, Oven

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .entity import WhirlpoolEntity, WhirlpoolOvenEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the light platform."""
    appliances_manager = config_entry.runtime_data
    async_add_entities(
        [
            *(
                WhirlpoolOvenLight(oven, cavity)
                for oven in appliances_manager.ovens
                for cavity in (OvenCavity.Upper, OvenCavity.Lower)
                if oven.get_oven_cavity_exists(cavity)
            ),
            *(
                WhirlpoolMicrowaveLight(microwave)
                for microwave in appliances_manager.microwaves
            ),
            *(
                WhirlpoolMicrowaveHoodLight(microwave)
                for microwave in appliances_manager.microwaves
                if microwave.supports_hood_light_level()
            ),
        ]
    )


class WhirlpoolOvenLight(WhirlpoolOvenEntity, LightEntity):
    """Light for an oven cavity."""

    _appliance: Oven

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    def __init__(self, appliance: Oven, cavity: OvenCavity) -> None:
        """Initialize the oven light."""
        super().__init__(appliance, cavity, "oven_light", "-light")

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the light is on."""
        return self._appliance.get_light(self.cavity)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        WhirlpoolOvenLight._check_service_request(
            await self._appliance.set_light(True, self.cavity)
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        WhirlpoolOvenLight._check_service_request(
            await self._appliance.set_light(False, self.cavity)
        )


class WhirlpoolMicrowaveLight(WhirlpoolEntity, LightEntity):
    """Cavity light for a microwave."""

    _appliance: Microwave

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_translation_key = "microwave_light"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave light."""
        super().__init__(appliance, unique_id_suffix="-light")

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the light is on."""
        return self._appliance.get_cavity_light()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        WhirlpoolMicrowaveLight._check_service_request(
            await self._appliance.set_cavity_light(True)
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        WhirlpoolMicrowaveLight._check_service_request(
            await self._appliance.set_cavity_light(False)
        )


HOOD_LIGHT_BRIGHTNESS = {
    HoodLightLevel.Low: 85,
    HoodLightLevel.Medium: 170,
    HoodLightLevel.High: 255,
}


class WhirlpoolMicrowaveHoodLight(WhirlpoolEntity, LightEntity):
    """Hood light for a microwave."""

    _appliance: Microwave
    _attr_translation_key = "microwave_hood_light"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave hood light."""
        super().__init__(appliance, unique_id_suffix="-hood_light")
        levels = appliance.get_hood_light_levels()
        if levels - {HoodLightLevel.Off}:
            self._attr_color_mode = ColorMode.BRIGHTNESS
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
        else:
            self._attr_color_mode = ColorMode.ONOFF
            self._attr_supported_color_modes = {ColorMode.ONOFF}
        self._levels = levels

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the hood light is on."""
        level = self._appliance.get_hood_light_level()
        if level is None:
            return None
        return level is not HoodLightLevel.Off

    @property
    @override
    def brightness(self) -> int | None:
        """Return the hood light brightness."""
        level = self._appliance.get_hood_light_level()
        if level is None or level is HoodLightLevel.Off:
            return None
        return HOOD_LIGHT_BRIGHTNESS.get(level)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the hood light on."""
        level = HoodLightLevel.High
        if (brightness := kwargs.get("brightness")) is not None:
            if brightness <= 85 and HoodLightLevel.Low in self._levels:
                level = HoodLightLevel.Low
            elif brightness <= 170 and HoodLightLevel.Medium in self._levels:
                level = HoodLightLevel.Medium
            elif HoodLightLevel.High in self._levels:
                level = HoodLightLevel.High
            elif HoodLightLevel.Medium in self._levels:
                level = HoodLightLevel.Medium
            elif HoodLightLevel.Low in self._levels:
                level = HoodLightLevel.Low
        elif HoodLightLevel.High not in self._levels:
            level = next(
                (
                    candidate
                    for candidate in (
                        HoodLightLevel.High,
                        HoodLightLevel.Medium,
                        HoodLightLevel.Low,
                    )
                    if candidate in self._levels
                ),
                HoodLightLevel.Low,
            )
        WhirlpoolMicrowaveHoodLight._check_service_request(
            await self._appliance.set_hood_light_level(level)
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the hood light off."""
        WhirlpoolMicrowaveHoodLight._check_service_request(
            await self._appliance.set_hood_light_level(HoodLightLevel.Off)
        )
