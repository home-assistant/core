"""Support for lights under the iGlo brand."""

from typing import Any, override

from iglo import Lamp
from iglo.lamp import MODE_WHITE
import probatio

from homeassistant.components.light import (
    PLATFORM_SCHEMA as LIGHT_PLATFORM_SCHEMA,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import color as color_util

DEFAULT_NAME = "iGlo Light"
DEFAULT_PORT = 8080

PLATFORM_SCHEMA = LIGHT_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)


def setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the iGlo lights."""
    host = config.get(CONF_HOST)
    name = config.get(CONF_NAME)
    port = config.get(CONF_PORT)
    add_entities([IGloLamp(name, host, port)], True)


class IGloLamp(LightEntity):
    """Representation of an iGlo light."""

    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, name, host, port):
        """Initialize the light."""

        self._name = name
        self._lamp = Lamp(0, host, port)

    @property
    @override
    def name(self):
        """Return the name of the light."""
        return self._name

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of this light between 0..255."""
        return int((self._lamp.state()["brightness"] / 200.0) * 255)

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the color mode of the light."""
        if self._lamp.state()["mode"] == MODE_WHITE:
            return ColorMode.COLOR_TEMP
        # The iglo library reports MODE_WHITE when an effect is active, this is not
        # supported by Home Assistant, just report ColorMode.HS
        return ColorMode.HS

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature value in Kelvin."""
        return self._lamp.state()["white"]

    @property
    @override
    def max_color_temp_kelvin(self) -> int:
        """Return the coldest color_temp_kelvin that this light supports."""
        return self._lamp.max_kelvin

    @property
    @override
    def min_color_temp_kelvin(self) -> int:
        """Return the warmest color_temp_kelvin that this light supports."""
        return self._lamp.min_kelvin

    @property
    @override
    def hs_color(self) -> tuple[float, float]:
        """Return the hs value."""
        return color_util.color_RGB_to_hs(*self._lamp.state()["rgb"])

    @property
    @override
    def effect(self) -> str:
        """Return the current effect."""
        return self._lamp.state()["effect"]

    @property
    @override
    def effect_list(self) -> list[str]:
        """Return the list of supported effects."""
        return self._lamp.effect_list()

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self._lamp.state()["on"]

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        if not self.is_on:
            self._lamp.switch(True)
        if LightServiceArgument.BRIGHTNESS in kwargs:
            brightness = int((kwargs[LightServiceArgument.BRIGHTNESS] / 255.0) * 200.0)
            self._lamp.brightness(brightness)
            return

        if LightServiceArgument.HS_COLOR in kwargs:
            rgb = color_util.color_hs_to_RGB(*kwargs[LightServiceArgument.HS_COLOR])
            self._lamp.rgb(*rgb)
            return

        if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
            self._lamp.white(kwargs[LightServiceArgument.COLOR_TEMP_KELVIN])
            return

        if LightServiceArgument.EFFECT in kwargs:
            effect = kwargs[LightServiceArgument.EFFECT]
            self._lamp.effect(effect)
            return

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        self._lamp.switch(False)
