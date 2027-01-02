"""Constants for cover entity platform."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

import probatio

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import CoverEntity

DOMAIN: Final = "cover"
DATA_COMPONENT: HassKey[EntityComponent[CoverEntity]] = HassKey(DOMAIN)


class CoverEntityCapabilityAttribute(StrEnum):
    """Capability attributes for cover entities."""

    SUPPORTED_SPEEDS = "supported_speeds"
    OPEN_TILT_POSITION = "open_tilt_position"
    CLOSED_TILT_POSITIONS = "closed_tilt_positions"
    TILT_START_ANGLE = "tilt_start_angle"
    TILT_END_ANGLE = "tilt_end_angle"


class CoverEntityStateAttribute(StrEnum):
    """State attributes for cover entities."""

    IS_CLOSED = "is_closed"
    CURRENT_POSITION = "current_position"
    CURRENT_TILT_POSITION = "current_tilt_position"


INTENT_OPEN_COVER = "HassOpenCover"
INTENT_CLOSE_COVER = "HassCloseCover"


class CoverEntityFeature(IntFlag):
    """Supported features of the cover entity."""

    OPEN = 1
    CLOSE = 2
    SET_POSITION = 4
    STOP = 8
    OPEN_TILT = 16
    CLOSE_TILT = 32
    STOP_TILT = 64
    SET_TILT_POSITION = 128
    SPEED = 256


class CoverSpeed(StrEnum):
    """Standard speeds for cover entities.

    Without a speed, the cover moves at the device's default speed.
    """

    # Move fast
    FAST = "fast"

    # Move at a speed between slow and fast
    MEDIUM = "medium"

    # Move slowly, e.g. to be quieter
    SLOW = "slow"


class CoverState(StrEnum):
    """State of Cover entities."""

    CLOSED = "closed"
    CLOSING = "closing"
    OPEN = "open"
    OPENING = "opening"


class CoverDeviceClass(StrEnum):
    """Device class for cover."""

    # Refer to the cover dev docs for device class descriptions
    AWNING = "awning"
    BLIND = "blind"
    CURTAIN = "curtain"
    DAMPER = "damper"
    DOOR = "door"
    GARAGE = "garage"
    GATE = "gate"
    SHADE = "shade"
    SHUTTER = "shutter"
    WINDOW = "window"


DEVICE_CLASSES_SCHEMA = probatio.All(probatio.Lower, probatio.Coerce(CoverDeviceClass))


class CoverService(StrEnum):
    """Store keys for cover services."""

    CLOSE = "close_cover"
    CLOSE_TILT = "close_cover_tilt"
    OPEN = "open_cover"
    OPEN_TILT = "open_cover_tilt"
    SET_POSITION = "set_cover_position"
    SET_TILT_POSITION = "set_cover_tilt_position"
    STOP = "stop_cover"
    STOP_TILT = "stop_cover_tilt"
    TOGGLE = "toggle"
    TOGGLE_TILT = "toggle_cover_tilt"


class CoverServiceArgument(StrEnum):
    """Store keys for cover service arguments."""

    POSITION = "position"
    SPEED = "speed"
    TILT_POSITION = "tilt_position"


_DEPRECATED_ATTR_CURRENT_POSITION = DeprecatedConstantEnum(
    CoverEntityStateAttribute.CURRENT_POSITION, "2028.2.0"
)
_DEPRECATED_ATTR_CURRENT_TILT_POSITION = DeprecatedConstantEnum(
    CoverEntityStateAttribute.CURRENT_TILT_POSITION, "2028.2.0"
)
_DEPRECATED_ATTR_IS_CLOSED = DeprecatedConstantEnum(
    CoverEntityStateAttribute.IS_CLOSED, "2028.2.0"
)
_DEPRECATED_ATTR_POSITION = DeprecatedConstantEnum(
    CoverServiceArgument.POSITION, "2028.2.0"
)
_DEPRECATED_ATTR_SPEED = DeprecatedConstantEnum(CoverServiceArgument.SPEED, "2028.2.0")
_DEPRECATED_ATTR_TILT_POSITION = DeprecatedConstantEnum(
    CoverServiceArgument.TILT_POSITION, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
