"""Const for LIFX."""

from enum import StrEnum
import logging
from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .manager import LIFXManager

DOMAIN = "lifx"
DATA_LIFX_MANAGER: HassKey[LIFXManager] = HassKey(DOMAIN)

CONF_GROUP = "group"
CONF_LABEL = "label"
CONF_MAC_ADDRESS = "mac_address"
CONF_NETWORK_NAME = "network_name"
CONF_SERIAL = "serial"
CONF_TITLE = "title"

IDENTIFY = "identify"
RESTART = "restart"

ATTR_RSSI = "rssi"


class LIFXComponent(StrEnum):
    """A component of a Ceiling or Mirror, as the key of its light entity."""

    UPLIGHT = "uplight"
    DOWNLIGHT = "downlight"
    FRONT = "front"
    BACK = "back"


class LIFXService(StrEnum):
    """Store keys for LIFX services."""

    EFFECT_CLOUDS = "effect_clouds"
    EFFECT_COLORLOOP = "effect_colorloop"
    EFFECT_COLORSWEEP = "effect_colorsweep"
    EFFECT_FLAME = "effect_flame"
    EFFECT_MORPH = "effect_morph"
    EFFECT_MOVE = "effect_move"
    EFFECT_PULSE = "effect_pulse"
    EFFECT_SKY = "effect_sky"
    EFFECT_STOP = "effect_stop"
    EFFECT_SUNRISE = "effect_sunrise"
    EFFECT_SUNSET = "effect_sunset"
    PAINT_THEME = "paint_theme"
    SET_HEV_CYCLE_STATE = "set_hev_cycle_state"
    SET_MOOD = "set_mood"
    SET_STATE = "set_state"


class LIFXServiceArgument(StrEnum):
    """Store keys for LIFX service arguments."""

    BRIGHTNESS = "brightness"
    BRIGHTNESS_PCT = "brightness_pct"
    CHANGE = "change"
    CLOUD_SATURATION_MAX = "cloud_saturation_max"
    CLOUD_SATURATION_MIN = "cloud_saturation_min"
    COLOR_NAME = "color_name"
    COLOR_TEMP_KELVIN = "color_temp_kelvin"
    CYCLES = "cycles"
    DIRECTION = "direction"
    DURATION = "duration"
    HS_COLOR = "hs_color"
    INFRARED = "infrared"
    MODE = "mode"
    MOOD = "mood"
    PALETTE = "palette"
    PERIOD = "period"
    POWER = "power"
    POWER_OFF = "power_off"
    POWER_ON = "power_on"
    RGB_COLOR = "rgb_color"
    SATURATION_MAX = "saturation_max"
    SATURATION_MIN = "saturation_min"
    SKY_TYPE = "sky_type"
    SPEED = "speed"
    SPREAD = "spread"
    THEME = "theme"
    TRANSITION = "transition"
    XY_COLOR = "xy_color"
    ZONES = "zones"


HEV_CYCLE_STATE = "hev_cycle_state"
LIFX_IDENTIFY_DELAY = 3.0
# A bulb often misses one poll and answers the next, so it is only shown as
# unavailable once it has missed this many in a row
MAX_MISSED_POLLS = 3
INFRARED_BRIGHTNESS = "infrared_brightness"
INFRARED_LEVELS = {
    "Disabled": 0.0,
    "25%": 0.25,
    "50%": 0.5,
    "100%": 1.0,
}

LOGGER = logging.getLogger(__package__)
