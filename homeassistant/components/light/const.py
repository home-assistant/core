"""Provides constants for lights."""

from datetime import timedelta
from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

import probatio

from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.typing import VolDictType
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from . import Profiles
    from .entity import LightEntity

DOMAIN: Final = "light"
DATA_COMPONENT: HassKey[EntityComponent[LightEntity]] = HassKey(DOMAIN)
SCAN_INTERVAL = timedelta(seconds=30)

DATA_PROFILES: HassKey[Profiles] = HassKey(f"{DOMAIN}_profiles")


class LightEntityCapabilityAttribute(StrEnum):
    """Capability attributes for light entities."""

    MIN_COLOR_TEMP_KELVIN = "min_color_temp_kelvin"
    MAX_COLOR_TEMP_KELVIN = "max_color_temp_kelvin"
    EFFECT_LIST = "effect_list"
    SUPPORTED_COLOR_MODES = "supported_color_modes"


class LightEntityStateAttribute(StrEnum):
    """State attributes for light entities."""

    EFFECT = "effect"
    COLOR_MODE = "color_mode"
    BRIGHTNESS = "brightness"
    COLOR_TEMP_KELVIN = "color_temp_kelvin"
    HS_COLOR = "hs_color"
    RGB_COLOR = "rgb_color"
    XY_COLOR = "xy_color"
    RGBW_COLOR = "rgbw_color"
    RGBWW_COLOR = "rgbww_color"


class LightEntityFeature(IntFlag):
    """Supported features of the light entity."""

    EFFECT = 4
    FLASH = 8
    TRANSITION = 32


class ColorMode(StrEnum):
    """Possible light color modes."""

    UNKNOWN = "unknown"
    """Ambiguous color mode"""
    ONOFF = "onoff"
    """Must be the only supported mode"""
    BRIGHTNESS = "brightness"
    """Must be the only supported mode"""
    COLOR_TEMP = "color_temp"
    HS = "hs"
    XY = "xy"
    RGB = "rgb"
    RGBW = "rgbw"
    RGBWW = "rgbww"
    WHITE = "white"
    """Must *NOT* be the only supported mode"""


VALID_COLOR_MODES = {
    ColorMode.ONOFF,
    ColorMode.BRIGHTNESS,
    ColorMode.COLOR_TEMP,
    ColorMode.HS,
    ColorMode.XY,
    ColorMode.RGB,
    ColorMode.RGBW,
    ColorMode.RGBWW,
    ColorMode.WHITE,
}
COLOR_MODES_BRIGHTNESS = VALID_COLOR_MODES - {ColorMode.ONOFF}
COLOR_MODES_COLOR = {
    ColorMode.HS,
    ColorMode.RGB,
    ColorMode.RGBW,
    ColorMode.RGBWW,
    ColorMode.XY,
}

# Default to the Philips Hue value that HA has always assumed
# https://developers.meethue.com/documentation/core-concepts
DEFAULT_MIN_KELVIN = 2000  # 500 mireds
DEFAULT_MAX_KELVIN = 6535  # 153 mireds


# If the light should flash, can be FLASH_SHORT or FLASH_LONG.
FLASH_SHORT = "short"
FLASH_LONG = "long"

# Apply an effect to the light, can be EFFECT_COLORLOOP.
EFFECT_COLORLOOP = "colorloop"
EFFECT_OFF = "off"
EFFECT_RANDOM = "random"
EFFECT_WHITE = "white"

COLOR_GROUP = "Color descriptors"
BRIGHTNESS_GROUP = "brightness"

LIGHT_PROFILES_FILE = "light_profiles.csv"

# Service call validation schemas
VALID_TRANSITION = probatio.All(probatio.Coerce(float), probatio.Clamp(min=0, max=6553))
VALID_BRIGHTNESS = probatio.All(probatio.Coerce(int), probatio.Clamp(min=0, max=255))
VALID_BRIGHTNESS_PCT = probatio.All(probatio.Coerce(float), probatio.Percentage())
VALID_BRIGHTNESS_STEP = probatio.All(
    probatio.Coerce(int), probatio.Clamp(min=-255, max=255)
)
VALID_BRIGHTNESS_STEP_PCT = probatio.All(
    probatio.Coerce(float), probatio.Clamp(min=-100, max=100)
)
VALID_FLASH = probatio.In([FLASH_SHORT, FLASH_LONG])


class LightService(StrEnum):
    """Store keys for light services."""

    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class LightServiceArgument(StrEnum):
    """Store keys for light service arguments."""

    BRIGHTNESS = "brightness"
    BRIGHTNESS_PCT = "brightness_pct"
    BRIGHTNESS_STEP = "brightness_step"
    BRIGHTNESS_STEP_PCT = "brightness_step_pct"
    COLOR_NAME = "color_name"
    COLOR_TEMP_KELVIN = "color_temp_kelvin"
    EFFECT = "effect"
    FLASH = "flash"
    HS_COLOR = "hs_color"
    PROFILE = "profile"
    RGB_COLOR = "rgb_color"
    RGBW_COLOR = "rgbw_color"
    RGBWW_COLOR = "rgbww_color"
    TRANSITION = "transition"
    WHITE = "white"
    XY_COLOR = "xy_color"


LIGHT_TURN_ON_SCHEMA: VolDictType = {
    probatio.Exclusive(LightServiceArgument.PROFILE, COLOR_GROUP): cv.string,
    LightServiceArgument.TRANSITION: VALID_TRANSITION,
    probatio.Exclusive(
        LightServiceArgument.BRIGHTNESS, BRIGHTNESS_GROUP
    ): VALID_BRIGHTNESS,
    probatio.Exclusive(
        LightServiceArgument.BRIGHTNESS_PCT, BRIGHTNESS_GROUP
    ): VALID_BRIGHTNESS_PCT,
    probatio.Exclusive(
        LightServiceArgument.BRIGHTNESS_STEP, BRIGHTNESS_GROUP
    ): VALID_BRIGHTNESS_STEP,
    probatio.Exclusive(
        LightServiceArgument.BRIGHTNESS_STEP_PCT, BRIGHTNESS_GROUP
    ): VALID_BRIGHTNESS_STEP_PCT,
    probatio.Exclusive(LightServiceArgument.COLOR_NAME, COLOR_GROUP): cv.string,
    probatio.Exclusive(
        LightServiceArgument.COLOR_TEMP_KELVIN, COLOR_GROUP
    ): cv.positive_int,
    probatio.Exclusive(LightServiceArgument.HS_COLOR, COLOR_GROUP): probatio.All(
        probatio.Coerce(tuple),
        probatio.ExactSequence(
            (
                probatio.All(probatio.Coerce(float), probatio.Range(min=0, max=360)),
                probatio.All(probatio.Coerce(float), probatio.Percentage()),
            )
        ),
    ),
    probatio.Exclusive(LightServiceArgument.RGB_COLOR, COLOR_GROUP): probatio.All(
        probatio.Coerce(tuple), probatio.ExactSequence((cv.byte,) * 3)
    ),
    probatio.Exclusive(LightServiceArgument.RGBW_COLOR, COLOR_GROUP): probatio.All(
        probatio.Coerce(tuple), probatio.ExactSequence((cv.byte,) * 4)
    ),
    probatio.Exclusive(LightServiceArgument.RGBWW_COLOR, COLOR_GROUP): probatio.All(
        probatio.Coerce(tuple), probatio.ExactSequence((cv.byte,) * 5)
    ),
    probatio.Exclusive(LightServiceArgument.XY_COLOR, COLOR_GROUP): probatio.All(
        probatio.Coerce(tuple), probatio.ExactSequence((cv.small_float, cv.small_float))
    ),
    probatio.Exclusive(LightServiceArgument.WHITE, COLOR_GROUP): probatio.Any(
        True, VALID_BRIGHTNESS
    ),
    LightServiceArgument.FLASH: VALID_FLASH,
    LightServiceArgument.EFFECT: cv.string,
}

LIGHT_TURN_OFF_SCHEMA: VolDictType = {
    LightServiceArgument.TRANSITION: VALID_TRANSITION,
    LightServiceArgument.FLASH: VALID_FLASH,
}

_DEPRECATED_ATTR_BRIGHTNESS = DeprecatedConstant(
    LightServiceArgument.BRIGHTNESS,
    "LightServiceArgument.BRIGHTNESS or LightEntityStateAttribute.BRIGHTNESS",
    "2028.2.0",
)
_DEPRECATED_ATTR_BRIGHTNESS_PCT = DeprecatedConstantEnum(
    LightServiceArgument.BRIGHTNESS_PCT, "2028.2.0"
)
_DEPRECATED_ATTR_BRIGHTNESS_STEP = DeprecatedConstantEnum(
    LightServiceArgument.BRIGHTNESS_STEP, "2028.2.0"
)
_DEPRECATED_ATTR_BRIGHTNESS_STEP_PCT = DeprecatedConstantEnum(
    LightServiceArgument.BRIGHTNESS_STEP_PCT, "2028.2.0"
)
_DEPRECATED_ATTR_COLOR_MODE = DeprecatedConstantEnum(
    LightEntityStateAttribute.COLOR_MODE, "2028.2.0"
)
_DEPRECATED_ATTR_COLOR_NAME = DeprecatedConstantEnum(
    LightServiceArgument.COLOR_NAME, "2028.2.0"
)
_DEPRECATED_ATTR_COLOR_TEMP_KELVIN = DeprecatedConstant(
    LightServiceArgument.COLOR_TEMP_KELVIN,
    "LightServiceArgument.COLOR_TEMP_KELVIN or LightEntityStateAttribute.COLOR_TEMP_KELVIN",
    "2028.2.0",
)
_DEPRECATED_ATTR_EFFECT = DeprecatedConstant(
    LightServiceArgument.EFFECT,
    "LightServiceArgument.EFFECT or LightEntityStateAttribute.EFFECT",
    "2028.2.0",
)
_DEPRECATED_ATTR_EFFECT_LIST = DeprecatedConstantEnum(
    LightEntityCapabilityAttribute.EFFECT_LIST, "2028.2.0"
)
_DEPRECATED_ATTR_FLASH = DeprecatedConstantEnum(LightServiceArgument.FLASH, "2028.2.0")
_DEPRECATED_ATTR_HS_COLOR = DeprecatedConstant(
    LightServiceArgument.HS_COLOR,
    "LightServiceArgument.HS_COLOR or LightEntityStateAttribute.HS_COLOR",
    "2028.2.0",
)
_DEPRECATED_ATTR_MAX_COLOR_TEMP_KELVIN = DeprecatedConstantEnum(
    LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN, "2028.2.0"
)
_DEPRECATED_ATTR_MIN_COLOR_TEMP_KELVIN = DeprecatedConstantEnum(
    LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN, "2028.2.0"
)
_DEPRECATED_ATTR_PROFILE = DeprecatedConstantEnum(
    LightServiceArgument.PROFILE, "2028.2.0"
)
_DEPRECATED_ATTR_RGBWW_COLOR = DeprecatedConstant(
    LightServiceArgument.RGBWW_COLOR,
    "LightServiceArgument.RGBWW_COLOR or LightEntityStateAttribute.RGBWW_COLOR",
    "2028.2.0",
)
_DEPRECATED_ATTR_RGBW_COLOR = DeprecatedConstant(
    LightServiceArgument.RGBW_COLOR,
    "LightServiceArgument.RGBW_COLOR or LightEntityStateAttribute.RGBW_COLOR",
    "2028.2.0",
)
_DEPRECATED_ATTR_RGB_COLOR = DeprecatedConstant(
    LightServiceArgument.RGB_COLOR,
    "LightServiceArgument.RGB_COLOR or LightEntityStateAttribute.RGB_COLOR",
    "2028.2.0",
)
_DEPRECATED_ATTR_SUPPORTED_COLOR_MODES = DeprecatedConstantEnum(
    LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_TRANSITION = DeprecatedConstantEnum(
    LightServiceArgument.TRANSITION, "2028.2.0"
)
_DEPRECATED_ATTR_WHITE = DeprecatedConstantEnum(LightServiceArgument.WHITE, "2028.2.0")
_DEPRECATED_ATTR_XY_COLOR = DeprecatedConstant(
    LightServiceArgument.XY_COLOR,
    "LightServiceArgument.XY_COLOR or LightEntityStateAttribute.XY_COLOR",
    "2028.2.0",
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
