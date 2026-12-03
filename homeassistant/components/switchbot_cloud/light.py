"""Support for SwitchBot Cloud lights."""

import asyncio
from typing import Any, ClassVar, override

from switchbot_api import Device, Remote, SwitchBotAPI
from switchbot_api.common import Commands
from switchbot_api.light import (
    CANDLE_WARMER_LAMP,
    CEILING_LIGHT,
    CEILING_LIGHT_PRO,
    COLOR_BULB,
    FLOOR_LAMP,
    PERMANENT_OUTDOOR_LIGHTS,
    RGBIC_NEON_ROPE_LIGHT,
    RGBIC_NEON_WIRE_ROPE_LIGHT,
    RGBICWW_FLOOR_LAMP,
    RGBICWW_STRIP_LIGHT,
    STRIP_LIGHT,
    STRIP_LIGHT_3,
    CandleWarmerLampCommands,
    CeilingLightCommands,
    CeilingLightProCommands,
    ColorBulbCommands,
    FloorLampCommands,
    LightEffect,
    PermanentOutdoorLightsCommands,
    RGBICNeonRopeLightCommands,
    RGBICNeonWireRopeLightCommands,
    RGBICWWFloorLampCommands,
    RGBICWWStripLightCommands,
    StripLight3Commands,
    StripLightCommands,
    light_effect_parameters,
)

from homeassistant.components.light import (
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SwitchbotCloudConfigEntry
from .const import AFTER_COMMAND_REFRESH, DOMAIN
from .coordinator import SwitchBotCoordinator
from .entity import SwitchBotCloudEntity


def _light_effect_key(effect: str) -> str:
    """Normalize an SDK preset name or user input to the effect key."""
    key = effect.lower().replace("'", "").replace(" ", "_")
    return "valentine_day" if key == "valentines_day" else key


_LIGHT_EFFECTS = {_light_effect_key(effect.name): effect for effect in LightEffect}


def value_map_brightness(value: int) -> int:
    """Return value for brightness map."""
    return int(value / 255 * 100)


def brightness_map_value(value: int) -> int:
    """Return brightness from map value."""
    return int(value * 255 / 100)


async def async_setup_entry(
    hass: HomeAssistant,
    config: SwitchbotCloudConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up SwitchBot Cloud entry."""
    data = config.runtime_data
    async_add_entities(
        _async_make_entity(data.api, device, coordinator)
        for device, coordinator in data.devices.lights
    )


class SwitchBotCloudLight(SwitchBotCloudEntity, LightEntity):
    """Provide shared behavior for SwitchBot Cloud lights."""

    _attr_is_on: bool | None = None
    _attr_name: str | None = None
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    _turn_on_command: Commands
    _turn_off_command: Commands
    _brightness_command: Commands
    _rgb_color_command: Commands = StripLightCommands.SET_COLOR
    _color_temperature_command: Commands = StripLight3Commands.SET_COLOR_TEMPERATURE
    _effect_command: ClassVar[Commands | None] = None
    _rgb_channel_order = (0, 1, 2)

    def __init__(
        self,
        api: SwitchBotAPI,
        device: Device | Remote,
        coordinator: SwitchBotCoordinator,
    ) -> None:
        """Initialize the light and expose its supported effects."""
        super().__init__(api, device, coordinator)
        if self._get_effect_command() is not None:
            self._attr_translation_key = "light"
            self._attr_supported_features = LightEntityFeature.EFFECT
            self._attr_effect_list = list(_LIGHT_EFFECTS)

    def _get_effect_command(self) -> Commands | None:
        """Return the effect command configured for the device class."""
        return self._effect_command

    def _get_default_color_mode(self) -> ColorMode:
        """Return the default color mode."""
        if not self.supported_color_modes:
            return ColorMode.UNKNOWN
        if ColorMode.BRIGHTNESS in self.supported_color_modes:
            return ColorMode.BRIGHTNESS
        if ColorMode.RGB in self.supported_color_modes:
            return ColorMode.RGB
        if ColorMode.COLOR_TEMP in self.supported_color_modes:
            return ColorMode.COLOR_TEMP
        return ColorMode.UNKNOWN

    @override
    def _set_attributes(self) -> None:
        """Set attributes from coordinator data."""
        if self.coordinator.data is None:
            return
        power: str | None = self.coordinator.data.get(
            "power"
        ) or self.coordinator.data.get("powerState")
        brightness: int | None = self.coordinator.data.get("brightness")
        color: str | None = self.coordinator.data.get("color")
        color_temperature: int | None = self.coordinator.data.get("colorTemperature")
        self._attr_is_on = power.lower() == "on" if power else None
        self._attr_brightness: int | None = (
            brightness_map_value(brightness) if brightness else None
        )
        self._attr_rgb_color: tuple | None = (
            (tuple(int(i) for i in color.split(":"))) if color else None
        )
        self._attr_color_temp_kelvin: int | None = color_temperature or None

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self.send_api_command(self._turn_off_command)
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        brightness: int | None = kwargs.get("brightness")
        rgb_color: tuple[int, int, int] | None = kwargs.get("rgb_color")
        color_temp_kelvin: int | None = kwargs.get("color_temp_kelvin")

        effect: str | None = kwargs.get(LightServiceArgument.EFFECT)
        effect_command = self._get_effect_command()
        preset = None
        if effect is not None and effect != EFFECT_OFF and effect_command is not None:
            effect_key = _light_effect_key(effect)
            preset = _LIGHT_EFFECTS.get(effect_key)
            if preset is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_effect",
                    translation_placeholders={"effect": effect},
                )
            effect = effect_key
            if not self.is_on:
                await self.send_api_command(self._turn_on_command)

        if rgb_color is not None:
            color_mode = ColorMode.RGB
        elif color_temp_kelvin is not None:
            color_mode = ColorMode.COLOR_TEMP
        else:
            color_mode = self._get_default_color_mode()
        if preset is None and self._attr_effect in (None, EFFECT_OFF):
            self._attr_color_mode = color_mode

        if brightness is not None:
            await self.send_api_command(
                self._brightness_command,
                parameters=str(value_map_brightness(brightness)),
            )

        if preset is not None and effect_command is not None:
            await self.send_api_command(
                effect_command,
                parameters=light_effect_parameters(effect_command, int(preset.value)),
            )
            self._attr_effect = effect
            self._attr_color_mode = ColorMode.BRIGHTNESS
        elif rgb_color is not None:
            await self.send_api_command(
                self._rgb_color_command,
                parameters=":".join(
                    str(rgb_color[index]) for index in self._rgb_channel_order
                ),
            )
            self._attr_color_mode = color_mode
            self._attr_effect = EFFECT_OFF if effect_command is not None else None
        elif color_temp_kelvin is not None:
            await self.send_api_command(
                self._color_temperature_command,
                parameters=str(color_temp_kelvin),
            )
            self._attr_color_mode = color_mode
            self._attr_effect = EFFECT_OFF if effect_command is not None else None
        elif brightness is None:
            await self.send_api_command(self._turn_on_command)

        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()


class SwitchBotCloudStripLight(SwitchBotCloudLight):
    """Represent a Strip Light."""

    _turn_on_command = StripLightCommands.ON
    _turn_off_command = StripLightCommands.OFF
    _brightness_command = StripLightCommands.SET_BRIGHTNESS
    _rgb_color_command = StripLightCommands.SET_COLOR
    _rgb_channel_order = (2, 1, 0)


class SwitchBotCloudCandleWarmerLamp(SwitchBotCloudLight):
    """Represent a Candle Warmer Lamp."""

    _turn_on_command = CandleWarmerLampCommands.ON
    _turn_off_command = CandleWarmerLampCommands.OFF
    _brightness_command = CandleWarmerLampCommands.SET_BRIGHTNESS
    _rgb_channel_order = (2, 1, 0)
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS


class SwitchBotCloudRGBICNeonRopeLight(SwitchBotCloudLight):
    """Represent an RGBIC Neon Rope Light."""

    _turn_on_command = RGBICNeonRopeLightCommands.ON
    _turn_off_command = RGBICNeonRopeLightCommands.OFF
    _brightness_command = RGBICNeonRopeLightCommands.SET_BRIGHTNESS
    _rgb_color_command = RGBICNeonRopeLightCommands.SET_COLOR
    _effect_command = RGBICNeonRopeLightCommands.SET_LIGHT_EFFECT


class SwitchBotCloudRGBICNeonWireRopeLight(SwitchBotCloudLight):
    """Represent an RGBIC Neon Wire Rope Light."""

    _turn_on_command = RGBICNeonWireRopeLightCommands.ON
    _turn_off_command = RGBICNeonWireRopeLightCommands.OFF
    _brightness_command = RGBICNeonWireRopeLightCommands.SET_BRIGHTNESS
    _rgb_color_command = RGBICNeonWireRopeLightCommands.SET_COLOR
    _effect_command = RGBICNeonWireRopeLightCommands.SET_LIGHT_EFFECT


class SwitchBotCloudRGBWWLight(SwitchBotCloudLight):
    """Provide RGB and color temperature control for RGBWW lights."""

    _attr_max_color_temp_kelvin = 6500
    _attr_min_color_temp_kelvin = 2700
    _attr_supported_color_modes = {ColorMode.RGB, ColorMode.COLOR_TEMP}


class SwitchBotCloudStripLight3(SwitchBotCloudRGBWWLight):
    """Represent a Strip Light 3."""

    _turn_on_command = StripLight3Commands.ON
    _turn_off_command = StripLight3Commands.OFF
    _brightness_command = StripLight3Commands.SET_BRIGHTNESS
    _rgb_color_command = StripLight3Commands.SET_COLOR
    _color_temperature_command = StripLight3Commands.SET_COLOR_TEMPERATURE


class SwitchBotCloudFloorLamp(SwitchBotCloudRGBWWLight):
    """Represent a Floor Lamp."""

    _turn_on_command = FloorLampCommands.ON
    _turn_off_command = FloorLampCommands.OFF
    _brightness_command = FloorLampCommands.SET_BRIGHTNESS
    _rgb_color_command = FloorLampCommands.SET_COLOR
    _color_temperature_command = FloorLampCommands.SET_COLOR_TEMPERATURE


class SwitchBotCloudColorBulb(SwitchBotCloudRGBWWLight):
    """Represent a Color Bulb."""

    _turn_on_command = ColorBulbCommands.ON
    _turn_off_command = ColorBulbCommands.OFF
    _brightness_command = ColorBulbCommands.SET_BRIGHTNESS
    _rgb_color_command = ColorBulbCommands.SET_COLOR
    _color_temperature_command = ColorBulbCommands.SET_COLOR_TEMPERATURE


class SwitchBotCloudRGBICWWFloorLamp(SwitchBotCloudRGBWWLight):
    """Represent an RGBICWW Floor Lamp."""

    _turn_on_command = RGBICWWFloorLampCommands.ON
    _turn_off_command = RGBICWWFloorLampCommands.OFF
    _brightness_command = RGBICWWFloorLampCommands.SET_BRIGHTNESS
    _rgb_color_command = RGBICWWFloorLampCommands.SET_COLOR
    _color_temperature_command = RGBICWWFloorLampCommands.SET_COLOR_TEMPERATURE
    _effect_command = RGBICWWFloorLampCommands.SET_LIGHT_EFFECT


class SwitchBotCloudPermanentOutdoorLights(SwitchBotCloudRGBWWLight):
    """Represent Permanent Outdoor Lights."""

    _turn_on_command = PermanentOutdoorLightsCommands.ON
    _turn_off_command = PermanentOutdoorLightsCommands.OFF
    _brightness_command = PermanentOutdoorLightsCommands.SET_BRIGHTNESS
    _rgb_color_command = PermanentOutdoorLightsCommands.SET_COLOR
    _color_temperature_command = PermanentOutdoorLightsCommands.SET_COLOR_TEMPERATURE
    _effect_command = PermanentOutdoorLightsCommands.SET_LIGHT_EFFECT


class SwitchBotCloudRGBICWWStripLight(SwitchBotCloudRGBWWLight):
    """Represent an RGBICWW Strip Light."""

    _turn_on_command = RGBICWWStripLightCommands.ON
    _turn_off_command = RGBICWWStripLightCommands.OFF
    _brightness_command = RGBICWWStripLightCommands.SET_BRIGHTNESS
    _rgb_color_command = RGBICWWStripLightCommands.SET_COLOR
    _color_temperature_command = RGBICWWStripLightCommands.SET_COLOR_TEMPERATURE
    _effect_command = RGBICWWStripLightCommands.SET_LIGHT_EFFECT


class SwitchBotCloudCeilingLight(SwitchBotCloudLight):
    """Represent a Ceiling Light."""

    _turn_on_command = CeilingLightCommands.ON
    _turn_off_command = CeilingLightCommands.OFF
    _brightness_command = CeilingLightCommands.SET_BRIGHTNESS
    _color_temperature_command = CeilingLightCommands.SET_COLOR_TEMPERATURE
    _rgb_channel_order = (2, 1, 0)
    _attr_max_color_temp_kelvin = 6500
    _attr_min_color_temp_kelvin = 2700
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP


class SwitchBotCloudCeilingLightPro(SwitchBotCloudCeilingLight):
    """Represent a Ceiling Light Pro."""

    _turn_on_command = CeilingLightProCommands.ON
    _turn_off_command = CeilingLightProCommands.OFF
    _brightness_command = CeilingLightProCommands.SET_BRIGHTNESS
    _color_temperature_command = CeilingLightProCommands.SET_COLOR_TEMPERATURE


@callback
def _async_make_entity(
    api: SwitchBotAPI, device: Device | Remote, coordinator: SwitchBotCoordinator
) -> SwitchBotCloudLight:
    """Make a SwitchBot Cloud light entity for the device type."""
    if device.device_type == STRIP_LIGHT:
        return SwitchBotCloudStripLight(api, device, coordinator)
    if device.device_type == STRIP_LIGHT_3:
        return SwitchBotCloudStripLight3(api, device, coordinator)
    if device.device_type == FLOOR_LAMP:
        return SwitchBotCloudFloorLamp(api, device, coordinator)
    if device.device_type == COLOR_BULB:
        return SwitchBotCloudColorBulb(api, device, coordinator)
    if device.device_type == RGBICWW_FLOOR_LAMP:
        return SwitchBotCloudRGBICWWFloorLamp(api, device, coordinator)
    if device.device_type == PERMANENT_OUTDOOR_LIGHTS:
        return SwitchBotCloudPermanentOutdoorLights(api, device, coordinator)
    if device.device_type == RGBICWW_STRIP_LIGHT:
        return SwitchBotCloudRGBICWWStripLight(api, device, coordinator)
    if device.device_type == CEILING_LIGHT:
        return SwitchBotCloudCeilingLight(api, device, coordinator)
    if device.device_type == CEILING_LIGHT_PRO:
        return SwitchBotCloudCeilingLightPro(api, device, coordinator)
    if device.device_type == RGBIC_NEON_ROPE_LIGHT:
        return SwitchBotCloudRGBICNeonRopeLight(api, device, coordinator)
    if device.device_type == RGBIC_NEON_WIRE_ROPE_LIGHT:
        return SwitchBotCloudRGBICNeonWireRopeLight(api, device, coordinator)
    if device.device_type == CANDLE_WARMER_LAMP:
        return SwitchBotCloudCandleWarmerLamp(api, device, coordinator)
    raise NotImplementedError(f"Unsupported device type: {device.device_type}")
