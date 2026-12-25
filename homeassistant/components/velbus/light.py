"""Support for Velbus light."""

from typing import Any, override

from velbusaio.channels import (
    Button as VelbusButton,
    Channel as VelbusChannel,
    Dimmer as VelbusDimmer,
)
from velbusaio.channels.edgelit import EdgeLitAmbient, EdgeLitFeedbackBase
from velbusaio.channels.led_pwm import LedPwmColorBase, LedPwmRgbw

from homeassistant.components.light import (
    FLASH_LONG,
    FLASH_SHORT,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from . import VelbusConfigEntry
from .entity import VelbusEntity, api_call
from .entity_discovery import async_setup_platform_discovery, discover_light_entities

BRIGHTNESS_SCALE = (1, 100)
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VelbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Velbus light based on config_entry."""
    await async_setup_platform_discovery(
        hass, entry, async_add_entities, discover_light_entities, Platform.LIGHT
    )


class VelbusLight(VelbusEntity, LightEntity):
    """Representation of a Velbus light."""

    _channel: VelbusDimmer
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_supported_features = LightEntityFeature.TRANSITION

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the light is on."""
        return self._channel.is_on()

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of the light."""
        return value_to_brightness(BRIGHTNESS_SCALE, self._channel.get_dimmer_state())

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the Velbus light to turn on."""
        if LightServiceArgument.BRIGHTNESS in kwargs:
            # Make sure a low but non-zero value is not rounded down to zero
            if kwargs[LightServiceArgument.BRIGHTNESS] == 0:
                brightness = 0
            else:
                brightness = max(
                    1,
                    int(
                        brightness_to_value(
                            BRIGHTNESS_SCALE, kwargs[LightServiceArgument.BRIGHTNESS]
                        )
                    ),
                )
            attr, *args = (
                "set_dimmer_state",
                brightness,
                kwargs.get(LightServiceArgument.TRANSITION, 0),
            )
        else:
            attr, *args = (
                "restore_dimmer_state",
                kwargs.get(LightServiceArgument.TRANSITION, 0),
            )
        await getattr(self._channel, attr)(*args)

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the velbus light to turn off."""
        attr, *args = (
            "set_dimmer_state",
            0,
            kwargs.get(LightServiceArgument.TRANSITION, 0),
        )
        await getattr(self._channel, attr)(*args)


class VelbusEdgeLitLight(VelbusEntity, LightEntity):
    """RGB edge-lit ambient or feedback light."""

    _channel: EdgeLitAmbient | EdgeLitFeedbackBase
    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, channel: EdgeLitAmbient | EdgeLitFeedbackBase) -> None:
        """Initialize edge-lit light on the module device."""
        super().__init__(channel)
        if isinstance(channel, EdgeLitFeedbackBase):
            self._attr_entity_registry_enabled_default = False
            serial = channel.get_module_serial()
            if serial in (None, "", "0"):
                serial = str(channel.get_module_address())
            self._attr_unique_id = f"{serial}-{channel.get_property_key()}"

    @property
    @override
    def is_on(self) -> bool:
        return self._channel.is_on()

    @property
    @override
    def brightness(self) -> int | None:
        if not self.is_on:
            return None
        return self._channel.get_brightness()

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        if not self.is_on:
            return None
        return self._channel.get_rgb()

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        red, green, blue = self._channel.get_rgb()
        brightness = self._channel.get_brightness()
        if LightServiceArgument.RGB_COLOR in kwargs:
            red, green, blue = kwargs[LightServiceArgument.RGB_COLOR]
        if LightServiceArgument.BRIGHTNESS in kwargs:
            brightness = int(kwargs[LightServiceArgument.BRIGHTNESS])
        elif brightness == 0:
            brightness = max(red, green, blue) or 255
        if LightServiceArgument.RGB_COLOR not in kwargs and max(red, green, blue) == 0:
            red, green, blue = (255, 255, 255)
        if isinstance(self._channel, EdgeLitFeedbackBase):
            await self._channel.apply_rgb(
                red, green, blue, brightness, turn_off=False, activate=True
            )
        else:
            await self._channel.apply_rgb(red, green, blue, brightness, turn_off=False)

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        red, green, blue = self._channel.get_rgb()
        if isinstance(self._channel, EdgeLitFeedbackBase):
            await self._channel.apply_rgb(
                red, green, blue, 0, turn_off=True, activate=True
            )
        else:
            await self._channel.apply_rgb(red, green, blue, 0, turn_off=True)


class VelbusLedPwmLight(VelbusEntity, LightEntity):
    """Representation of a VMB4LEDPWM logical RGB or RGBW light."""

    _channel: LedPwmColorBase

    def __init__(self, channel: LedPwmColorBase) -> None:
        """Initialize an LED PWM color light."""
        super().__init__(channel)
        if isinstance(channel, LedPwmRgbw):
            self._attr_color_mode = ColorMode.RGBW
            self._attr_supported_color_modes = {ColorMode.RGBW}
        else:
            self._attr_color_mode = ColorMode.RGB
            self._attr_supported_color_modes = {ColorMode.RGB}

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the light is on."""
        return self._channel.is_on()

    @property
    @override
    def brightness(self) -> int | None:
        """Return color brightness (max RGBW components)."""
        if not self.is_on:
            return None
        return self._channel.get_brightness()

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return the current RGBW color when supported."""
        if self._attr_color_mode != ColorMode.RGBW:
            return None
        if not self.is_on:
            return None
        return self._channel.get_rgbw()

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the current RGB color when in RGB mode."""
        if self._attr_color_mode != ColorMode.RGB:
            return None
        if not self.is_on:
            return None
        red, green, blue, _white = self._channel.get_rgbw()
        return (red, green, blue)

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Set LED PWM color and/or brightness."""
        channel = self._channel
        if LightServiceArgument.BRIGHTNESS in kwargs:
            brightness = int(kwargs[LightServiceArgument.BRIGHTNESS])
            if LightServiceArgument.RGBW_COLOR in kwargs:
                rgbw = kwargs[LightServiceArgument.RGBW_COLOR]
                await channel.set_rgbw_color(
                    int(rgbw[0]),
                    int(rgbw[1]),
                    int(rgbw[2]),
                    int(rgbw[3]),
                    brightness=brightness,
                    reference_brightness=brightness,
                )
            elif (
                self._attr_color_mode == ColorMode.RGB
                and LightServiceArgument.RGB_COLOR in kwargs
            ):
                rgb = kwargs[LightServiceArgument.RGB_COLOR]
                await channel.set_rgb_color(
                    int(rgb[0]),
                    int(rgb[1]),
                    int(rgb[2]),
                    brightness=brightness,
                    reference_brightness=brightness,
                )
            else:
                await channel.set_brightness_only(brightness)
            return

        if LightServiceArgument.RGBW_COLOR in kwargs:
            rgbw = kwargs[LightServiceArgument.RGBW_COLOR]
            await channel.set_rgbw_preserve_brightness(
                int(rgbw[0]),
                int(rgbw[1]),
                int(rgbw[2]),
                int(rgbw[3]),
            )
            return

        if (
            self._attr_color_mode == ColorMode.RGB
            and LightServiceArgument.RGB_COLOR in kwargs
        ):
            rgb = kwargs[LightServiceArgument.RGB_COLOR]
            await channel.set_rgb_preserve_brightness(
                int(rgb[0]), int(rgb[1]), int(rgb[2])
            )
            return

        await channel.turn_on_restored(already_on=self.is_on)

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the LED PWM light off."""
        await self._channel.set_color(0, 0, 0, brightness=0, white=0)


class VelbusButtonLight(VelbusEntity, LightEntity):
    """Representation of a Velbus light."""

    _channel: VelbusButton
    _attr_entity_registry_enabled_default = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_supported_features = LightEntityFeature.FLASH
    _attr_translation_key = "button_light"

    def __init__(self, channel: VelbusChannel) -> None:
        """Initialize the button light (led)."""
        super().__init__(channel)
        del self._attr_name
        self._attr_translation_placeholders = {"channel_name": channel.get_name()}

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the light is on."""
        return self._channel.is_on()

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the Velbus light to turn on."""
        if (flash := LightServiceArgument.FLASH in kwargs) and kwargs[
            LightServiceArgument.FLASH
        ] == FLASH_LONG:
            await self._channel.set_led_state("slow")
        elif flash and kwargs[LightServiceArgument.FLASH] == FLASH_SHORT:
            await self._channel.set_led_state("fast")
        else:
            await self._channel.set_led_state("on")

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the velbus light to turn off."""
        await self._channel.set_led_state("off")
