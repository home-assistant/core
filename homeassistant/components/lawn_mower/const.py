"""Constants for the lawn mower integration."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import LawnMowerEntity

DOMAIN: Final = "lawn_mower"
DATA_COMPONENT: HassKey[EntityComponent[LawnMowerEntity]] = HassKey(DOMAIN)


class LawnMowerActivity(StrEnum):
    """Activity state of lawn mower devices."""

    ERROR = "error"
    """Device is in error state, needs assistance."""

    PAUSED = "paused"
    """Paused during activity."""

    MOWING = "mowing"
    """Device is mowing."""

    DOCKED = "docked"
    """Device is docked."""

    RETURNING = "returning"
    """Device is returning."""

    IDLE = "idle"
    """Device is stopped, but neither docked nor paused."""


class LawnMowerEntityFeature(IntFlag):
    """Supported features of the lawn mower entity."""

    START_MOWING = 1
    PAUSE = 2
    DOCK = 4
    STOP = 8


class LawnMowerService(StrEnum):
    """Store keys for lawn mower services."""

    DOCK = "dock"
    PAUSE = "pause"
    START_MOWING = "start_mowing"
    STOP = "stop"


_DEPRECATED_SERVICE_DOCK = DeprecatedConstantEnum(LawnMowerService.DOCK, "2028.2.0")
_DEPRECATED_SERVICE_PAUSE = DeprecatedConstantEnum(LawnMowerService.PAUSE, "2028.2.0")
_DEPRECATED_SERVICE_START_MOWING = DeprecatedConstantEnum(
    LawnMowerService.START_MOWING, "2028.2.0"
)
_DEPRECATED_SERVICE_STOP = DeprecatedConstantEnum(LawnMowerService.STOP, "2028.2.0")

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
