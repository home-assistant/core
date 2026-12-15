"""Constants for the fan component."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import FanEntity

DOMAIN: Final = "fan"
DATA_COMPONENT: HassKey[EntityComponent[FanEntity]] = HassKey(DOMAIN)

DIRECTION_FORWARD = "forward"
DIRECTION_REVERSE = "reverse"


class FanEntityCapabilityAttribute(StrEnum):
    """Capability attributes for fan entities."""

    PRESET_MODES = "preset_modes"


class FanEntityStateAttribute(StrEnum):
    """State attributes for fan entities."""

    DIRECTION = "direction"
    OSCILLATING = "oscillating"
    PERCENTAGE = "percentage"
    PERCENTAGE_STEP = "percentage_step"
    PRESET_MODE = "preset_mode"


class FanEntityFeature(IntFlag):
    """Supported features of the fan entity."""

    SET_SPEED = 1
    OSCILLATE = 2
    DIRECTION = 4
    PRESET_MODE = 8
    TURN_OFF = 16
    TURN_ON = 32


class FanService(StrEnum):
    """Store keys for fan services."""

    DECREASE_SPEED = "decrease_speed"
    INCREASE_SPEED = "increase_speed"
    OSCILLATE = "oscillate"
    SET_DIRECTION = "set_direction"
    SET_PERCENTAGE = "set_percentage"
    SET_PRESET_MODE = "set_preset_mode"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class FanServiceArgument(StrEnum):
    """Store keys for fan service arguments."""

    DIRECTION = "direction"
    OSCILLATING = "oscillating"
    PERCENTAGE = "percentage"
    PERCENTAGE_STEP = "percentage_step"
    PRESET_MODE = "preset_mode"


_DEPRECATED_ATTR_DIRECTION = DeprecatedConstant(
    FanEntityStateAttribute.DIRECTION,
    "FanEntityStateAttribute.DIRECTION or FanServiceArgument.DIRECTION",
    "2028.2.0",
)
_DEPRECATED_ATTR_OSCILLATING = DeprecatedConstant(
    FanEntityStateAttribute.OSCILLATING,
    "FanEntityStateAttribute.OSCILLATING or FanServiceArgument.OSCILLATING",
    "2028.2.0",
)
_DEPRECATED_ATTR_PERCENTAGE = DeprecatedConstant(
    FanEntityStateAttribute.PERCENTAGE,
    "FanEntityStateAttribute.PERCENTAGE or FanServiceArgument.PERCENTAGE",
    "2028.2.0",
)
_DEPRECATED_ATTR_PERCENTAGE_STEP = DeprecatedConstant(
    FanEntityStateAttribute.PERCENTAGE_STEP,
    "FanEntityStateAttribute.PERCENTAGE_STEP or FanServiceArgument.PERCENTAGE_STEP",
    "2028.2.0",
)
_DEPRECATED_ATTR_PRESET_MODE = DeprecatedConstant(
    FanServiceArgument.PRESET_MODE,
    "FanServiceArgument.PRESET_MODE or FanEntityStateAttribute.PRESET_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_PRESET_MODES = DeprecatedConstantEnum(
    FanEntityCapabilityAttribute.PRESET_MODES, "2028.2.0"
)
_DEPRECATED_SERVICE_DECREASE_SPEED = DeprecatedConstantEnum(
    FanService.DECREASE_SPEED, "2028.2.0"
)
_DEPRECATED_SERVICE_INCREASE_SPEED = DeprecatedConstantEnum(
    FanService.INCREASE_SPEED, "2028.2.0"
)
_DEPRECATED_SERVICE_OSCILLATE = DeprecatedConstantEnum(FanService.OSCILLATE, "2028.2.0")
_DEPRECATED_SERVICE_SET_DIRECTION = DeprecatedConstantEnum(
    FanService.SET_DIRECTION, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_PERCENTAGE = DeprecatedConstantEnum(
    FanService.SET_PERCENTAGE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_PRESET_MODE = DeprecatedConstantEnum(
    FanService.SET_PRESET_MODE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
