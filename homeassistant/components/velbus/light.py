"""Support for Velbus light."""

from typing import Any, cast, override

from velbusaio.channels import (
    Button as VelbusButton,
    Channel as VelbusChannel,
    Dimmer as VelbusDimmer,
)
from velbusaio.channels.edgelit import EdgeLitAmbient, EdgeLitFeedbackBase

try:
    from velbusaio.channels.led_pwm import LedPwmColorBase, LedPwmRgb, LedPwmRgbw
except ImportError:  # pragma: no cover — velbus-aio may lag HA integration
    LedPwmColorBase = VelbusChannel  # type: ignore[misc, assignment]
    LedPwmRgb = LedPwmRgbw = None  # type: ignore[misc, assignment]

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
        await self._channel.apply_rgb(red, green, blue, 0, turn_off=True)


def _led_pwm_is_rgbw(channel: LedPwmColorBase) -> bool:
    """Return whether the channel is a four-component LED PWM light."""
    if LedPwmRgb is not None and isinstance(channel, LedPwmRgb):
        return False
    if LedPwmRgbw is not None and isinstance(channel, LedPwmRgbw):
        return True
    get_rgbw = getattr(channel, "get_rgbw", None)
    return callable(get_rgbw)


def _led_pwm_read_rgb(channel: LedPwmColorBase) -> tuple[int, int, int]:
    """Return RGB components on the HA 0-255 scale."""
    return channel.get_rgb()


def _led_pwm_read_rgbw(channel: LedPwmColorBase) -> tuple[int, int, int, int]:
    """Return RGBW components on the HA 0-255 scale."""
    if LedPwmRgbw is not None and isinstance(channel, LedPwmRgbw):
        return channel.get_rgbw()
    if _led_pwm_is_rgbw(channel):
        get_rgbw = channel.get_rgbw  # type: ignore[attr-defined]
        return cast(tuple[int, int, int, int], get_rgbw())
    red, green, blue = _led_pwm_read_rgb(channel)
    return (red, green, blue, 0)


def _led_pwm_read_brightness(channel: LedPwmColorBase) -> int:
    """Return color brightness (HA scale), including the white channel for RGBW."""
    get_brightness = getattr(channel, "get_brightness", None)
    if callable(get_brightness):
        return int(get_brightness())
    red, green, blue, white = _led_pwm_read_rgbw(channel)
    return max(red, green, blue, white)


def _scale_rgb_components(
    rgb: tuple[int, int, int], old_brightness: int, new_brightness: int
) -> tuple[int, int, int]:
    """Scale RGB when only the brightness slider changes."""
    safe_old = old_brightness if old_brightness > 0 else 1
    factor = new_brightness / safe_old

    def _scale(component: int) -> int:
        if component == 0:
            return 0
        if old_brightness <= 0:
            return max(0, min(255, int(max(component, 1) * factor)))
        return max(0, min(255, int(component * factor)))

    return (_scale(rgb[0]), _scale(rgb[1]), _scale(rgb[2]))


def _scale_rgbw_components(
    rgbw: tuple[int, int, int, int], old_brightness: int, new_brightness: int
) -> tuple[int, int, int, int]:
    """Scale RGBW when only the brightness slider changes."""
    red, green, blue, white = rgbw
    scaled_red, scaled_green, scaled_blue = _scale_rgb_components(
        (red, green, blue), old_brightness, new_brightness
    )
    safe_old = old_brightness if old_brightness > 0 else 1
    factor = new_brightness / safe_old

    def _scale_white(component: int) -> int:
        if component == 0:
            return 0
        if old_brightness <= 0:
            return max(0, min(255, int(max(component, 1) * factor)))
        return max(0, min(255, int(component * factor)))

    return (scaled_red, scaled_green, scaled_blue, _scale_white(white))


class VelbusLedPwmLight(VelbusEntity, LightEntity):
    """Representation of a VMB4LEDPWM logical RGB or RGBW light.

    RGB channels may be exposed as RGBW in HA for brightness/color-wheel parity
    (see signum-home-assistant-integration).
    """

    _channel: LedPwmColorBase
    _serve_rgb_as_rgbw = True

    def __init__(self, channel: LedPwmColorBase) -> None:
        """Initialize an LED PWM color light."""
        super().__init__(channel)
        rgbw_channel = _led_pwm_is_rgbw(channel)
        if rgbw_channel or self._serve_rgb_as_rgbw:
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
        return _led_pwm_read_brightness(self._channel)

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return the current RGBW color when supported."""
        if self._attr_color_mode != ColorMode.RGBW:
            return None
        if not self.is_on:
            return None
        return _led_pwm_read_rgbw(self._channel)

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the current RGB color when in RGB mode."""
        if self._attr_color_mode != ColorMode.RGB:
            return None
        if not self.is_on:
            return None
        return _led_pwm_read_rgb(self._channel)

    async def _async_set_color(
        self,
        red: int,
        green: int,
        blue: int,
        *,
        brightness: int,
        white: int = 0,
    ) -> None:
        await self._channel.set_color(
            red,
            green,
            blue,
            brightness=brightness,
            white=white,
        )

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Set LED PWM color and/or brightness."""
        if LightServiceArgument.BRIGHTNESS in kwargs:
            brightness = int(kwargs[LightServiceArgument.BRIGHTNESS])
            red, green, blue, white = _led_pwm_read_rgbw(self._channel)
            old_brightness = _led_pwm_read_brightness(self._channel)

            if LightServiceArgument.RGBW_COLOR in kwargs:
                rgbw = kwargs[LightServiceArgument.RGBW_COLOR]
                red, green, blue, white = (
                    int(rgbw[0]),
                    int(rgbw[1]),
                    int(rgbw[2]),
                    int(rgbw[3]),
                )
            elif (
                self._attr_color_mode == ColorMode.RGB
                and LightServiceArgument.RGB_COLOR in kwargs
            ):
                rgb = kwargs[LightServiceArgument.RGB_COLOR]
                red, green, blue = int(rgb[0]), int(rgb[1]), int(rgb[2])
            elif LightServiceArgument.RGBW_COLOR not in kwargs and (
                self._attr_color_mode == ColorMode.RGBW or old_brightness > 0
            ):
                if max(red, green, blue, white) == 0:
                    red, green, blue, white = 254, 254, 254, 0
                    old_brightness = max(red, green, blue, white)
                if self._attr_color_mode == ColorMode.RGBW:
                    red, green, blue, white = _scale_rgbw_components(
                        (red, green, blue, white), old_brightness, brightness
                    )
                else:
                    red, green, blue = _scale_rgb_components(
                        (red, green, blue), old_brightness, brightness
                    )

            await self._async_set_color(
                red,
                green,
                blue,
                brightness=brightness,
                white=white,
            )
            return

        if LightServiceArgument.RGBW_COLOR in kwargs:
            rgbw = kwargs[LightServiceArgument.RGBW_COLOR]
            color_brightness = max(
                int(rgbw[0]), int(rgbw[1]), int(rgbw[2]), int(rgbw[3])
            )
            brightness = (
                _led_pwm_read_brightness(self._channel)
                if self.is_on and self.brightness
                else color_brightness
            )
            await self._async_set_color(
                int(rgbw[0]),
                int(rgbw[1]),
                int(rgbw[2]),
                brightness=brightness or color_brightness,
                white=int(rgbw[3]),
            )
            return

        if (
            self._attr_color_mode == ColorMode.RGB
            and LightServiceArgument.RGB_COLOR in kwargs
        ):
            rgb = kwargs[LightServiceArgument.RGB_COLOR]
            brightness = _led_pwm_read_brightness(self._channel) or max(rgb)
            await self._async_set_color(
                int(rgb[0]),
                int(rgb[1]),
                int(rgb[2]),
                brightness=brightness,
            )
            return

        if self.is_on:
            red, green, blue, white = _led_pwm_read_rgbw(self._channel)
            brightness = _led_pwm_read_brightness(self._channel)
            await self._async_set_color(
                red, green, blue, brightness=brightness, white=white
            )
            return

        red, green, blue, white = _led_pwm_read_rgbw(self._channel)
        stored_brightness = _led_pwm_read_brightness(self._channel)
        if max(red, green, blue, white) > 0:
            brightness = stored_brightness or max(red, green, blue, white)
            await self._async_set_color(
                red, green, blue, brightness=brightness, white=white
            )
            return

        await self._async_set_color(254, 254, 254, brightness=254, white=0)

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the LED PWM light off."""
        await self._async_set_color(0, 0, 0, brightness=0, white=0)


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
