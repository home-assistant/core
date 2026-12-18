"""Support for Nanoleaf Lights."""

from typing import Any, override

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import NanoleafConfigEntry, NanoleafCoordinator
from .entity import NanoleafEntity, async_handle_nanoleaf_errors

RESERVED_EFFECTS = ("*Solid*", "*Static*", "*Dynamic*")
# Reported as the active effect while a Screen Mirroring mode of a Nanoleaf 4D runs.
EMERSION_EFFECT = "*Emersion*"
DEFAULT_NAME = "Nanoleaf"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NanoleafConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Nanoleaf light."""
    async_add_entities([NanoleafLight(entry.runtime_data)])


class NanoleafLight(NanoleafEntity, LightEntity):
    """Representation of a Nanoleaf Light."""

    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    _attr_supported_features = LightEntityFeature.EFFECT | LightEntityFeature.TRANSITION
    _attr_name = None
    _attr_translation_key = "light"

    def __init__(self, coordinator: NanoleafCoordinator) -> None:
        """Initialize the Nanoleaf light."""
        super().__init__(coordinator)
        self._attr_unique_id = self._nanoleaf.serial_no
        self._attr_max_color_temp_kelvin = self._nanoleaf.color_temperature_max
        self._attr_min_color_temp_kelvin = self._nanoleaf.color_temperature_min

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of the light."""
        return int(self._nanoleaf.brightness * 2.55)

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature value in Kelvin."""
        return self._nanoleaf.color_temperature

    @property
    @override
    def effect(self) -> str | None:
        """Return the current effect."""
        # The API returns the *Solid* effect if the Nanoleaf is in HS or CT mode.
        # The effects *Static* and *Dynamic* are not supported by Home Assistant.
        # These reserved effects are implicitly set and are not in the effect_list.
        # https://forum.nanoleaf.me/docs/openapi#_byoot0bams8f
        effect = self._nanoleaf.effect
        if effect == EMERSION_EFFECT:
            # Screen Mirroring modes (1D, 2D, 3D, 4D) are offered as effects.
            return self._nanoleaf.selected_emersion
        return None if not effect or effect in RESERVED_EFFECTS else effect

    @property
    @override
    def effect_list(self) -> list[str]:
        """Return the list of supported effects.

        Devices with Screen Mirroring (Nanoleaf 4D) additionally offer their
        modes (1D, 2D, 3D, 4D) as effects. A regular effect with the same name
        takes precedence.
        """
        effects = self._nanoleaf.effects_list
        return [
            *effects,
            *(mode for mode in self._nanoleaf.emersion_list if mode not in effects),
        ]

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self._nanoleaf.is_on

    @property
    @override
    def hs_color(self) -> tuple[int, int]:
        """Return the color in HS."""
        return self._nanoleaf.hue, self._nanoleaf.saturation

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the color mode of the light."""
        # According to API docs, color mode is "ct", "effect" or "hs"
        # https://forum.nanoleaf.me/docs/openapi#_4qgqrz96f44d
        if self._nanoleaf.color_mode == "ct":
            return ColorMode.COLOR_TEMP
        # Home Assistant does not have an "effect" color mode, just report hs
        return ColorMode.HS

    @override
    @async_handle_nanoleaf_errors
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)
        hs_color = kwargs.get(LightServiceArgument.HS_COLOR)
        color_temp_kelvin = kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)
        effect = kwargs.get(LightServiceArgument.EFFECT)
        transition = kwargs.get(LightServiceArgument.TRANSITION)

        if effect:
            if effect not in self.effect_list:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_effect",
                    translation_placeholders={"effect": str(effect)},
                )
            if effect in self._nanoleaf.effects_list:
                await self._nanoleaf.set_effect(effect)
            else:
                # Not a regular effect, so it is a Screen Mirroring mode.
                await self._nanoleaf.set_emersion(effect)
        elif hs_color:
            hue, saturation = hs_color
            await self._nanoleaf.set_hue(int(hue))
            await self._nanoleaf.set_saturation(int(saturation))
        elif color_temp_kelvin:
            await self._nanoleaf.set_color_temperature(color_temp_kelvin)
        if transition:
            if brightness:  # tune to the required brightness in n seconds
                await self._nanoleaf.set_brightness(
                    int(brightness / 2.55),
                    transition=int(kwargs[LightServiceArgument.TRANSITION]),
                )
            else:  # If brightness is not specified, assume full brightness
                await self._nanoleaf.set_brightness(100, transition=int(transition))
        else:  # If no transition is occurring, turn on the light
            await self._nanoleaf.turn_on()
            if brightness:
                await self._nanoleaf.set_brightness(int(brightness / 2.55))
        await self.coordinator.async_refresh()

    @override
    @async_handle_nanoleaf_errors
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        transition: float | None = kwargs.get(LightServiceArgument.TRANSITION)
        await self._nanoleaf.turn_off(None if transition is None else int(transition))
        await self.coordinator.async_refresh()
