"""WiZ integration light platform."""

from typing import Any, override

from pywizlight import PilotBuilder
from pywizlight.bulblibrary import BulbClass, BulbType, Features
from pywizlight.scenes import get_id_from_scene_name

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
    filter_supported_color_modes,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WizConfigEntry, WizData
from .entity import WizToggleEntity, wiz_exception_handler

RGB_WHITE_CHANNELS_COLOR_MODE = {1: ColorMode.RGBW, 2: ColorMode.RGBWW}


def _async_pilot_builder(**kwargs: Any) -> PilotBuilder:
    """Create the PilotBuilder for turn on."""
    brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)

    if LightServiceArgument.RGBWW_COLOR in kwargs:
        return PilotBuilder(
            brightness=brightness, rgbww=kwargs[LightServiceArgument.RGBWW_COLOR]
        )

    if LightServiceArgument.RGBW_COLOR in kwargs:
        return PilotBuilder(
            brightness=brightness, rgbw=kwargs[LightServiceArgument.RGBW_COLOR]
        )

    if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
        return PilotBuilder(
            brightness=brightness,
            colortemp=kwargs[LightServiceArgument.COLOR_TEMP_KELVIN],
        )

    if LightServiceArgument.EFFECT in kwargs:
        scene_id = get_id_from_scene_name(kwargs[LightServiceArgument.EFFECT])
        if scene_id == 1000:  # rhythm
            return PilotBuilder()
        return PilotBuilder(brightness=brightness, scene=scene_id)

    return PilotBuilder(brightness=brightness)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WizConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the WiZ Platform from config_flow."""
    if entry.runtime_data.bulb.bulbtype.bulb_type != BulbClass.SOCKET:
        async_add_entities([WizBulbEntity(entry.runtime_data, entry.title)])


class WizBulbEntity(WizToggleEntity, LightEntity):
    """Representation of WiZ Light bulb."""

    _attr_name = None
    _fixed_color_mode: ColorMode | None = None

    def __init__(self, wiz_data: WizData, name: str) -> None:
        """Initialize an WiZLight."""
        super().__init__(wiz_data, name)
        bulb_type: BulbType = self._device.bulbtype
        features: Features = bulb_type.features
        color_modes = {ColorMode.ONOFF}
        if features.color:
            color_modes.add(RGB_WHITE_CHANNELS_COLOR_MODE[bulb_type.white_channels])
        if features.color_tmp:
            color_modes.add(ColorMode.COLOR_TEMP)
            kelvin = bulb_type.kelvin_range
            self._attr_max_color_temp_kelvin = kelvin.max
            self._attr_min_color_temp_kelvin = kelvin.min
        if features.brightness:
            color_modes.add(ColorMode.BRIGHTNESS)
        self._attr_supported_color_modes = filter_supported_color_modes(color_modes)
        if len(self._attr_supported_color_modes) == 1:
            # If the light supports only a single color mode, set it now
            self._attr_color_mode = next(iter(self._attr_supported_color_modes))
        self._attr_effect_list = wiz_data.scenes
        if bulb_type.features.effect:
            self._attr_supported_features = LightEntityFeature.EFFECT
        self._async_update_attrs()

    @callback
    @override
    def _async_update_attrs(self) -> None:
        """Handle updating _attr values."""
        if (state := self._state) is None:
            super()._async_update_attrs()
            return

        if (brightness := state.get_brightness()) is not None:
            self._attr_brightness = max(0, min(255, brightness))

        color_modes = self.supported_color_modes
        assert color_modes is not None

        if ColorMode.COLOR_TEMP in color_modes and (
            color_temp := state.get_colortemp()
        ):
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_color_temp_kelvin = color_temp
        elif (
            ColorMode.RGBWW in color_modes and (rgbww := state.get_rgbww()) is not None
        ):
            self._attr_color_mode = ColorMode.RGBWW
            self._attr_rgbww_color = rgbww
        elif ColorMode.RGBW in color_modes and (rgbw := state.get_rgbw()) is not None:
            self._attr_color_mode = ColorMode.RGBW
            self._attr_rgbw_color = rgbw
        elif len(color_modes) == 1:
            self._attr_color_mode = next(iter(color_modes))
        else:
            # The bulb reports none of the values a color mode is picked from,
            # so with more than one to choose from it cannot be told which is
            # active.
            self._attr_color_mode = ColorMode.UNKNOWN

        self._attr_effect = effect = state.get_scene()
        if effect is not None:
            if brightness is not None:
                self._attr_color_mode = ColorMode.BRIGHTNESS
            else:
                self._attr_color_mode = ColorMode.ONOFF

        super()._async_update_attrs()

    @override
    @wiz_exception_handler
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        await self._device.turn_on(_async_pilot_builder(**kwargs))
        await self.coordinator.async_request_refresh()
