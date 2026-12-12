"""Support for vacuum cleaner robots (botvacs)."""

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
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .entity import StateVacuumEntity

DOMAIN: Final = "vacuum"

DATA_COMPONENT: HassKey[EntityComponent[StateVacuumEntity]] = HassKey(DOMAIN)

ISSUE_SEGMENTS_CHANGED = "segments_changed"


class VacuumActivity(StrEnum):
    """Vacuum activity states."""

    CLEANING = "cleaning"
    DOCKED = "docked"
    IDLE = "idle"
    PAUSED = "paused"
    RETURNING = "returning"
    ERROR = "error"


class VacuumEntityCapabilityAttribute(StrEnum):
    """Capability attributes for vacuum devices."""

    FAN_SPEED_LIST = "fan_speed_list"


class VacuumEntityStateAttribute(StrEnum):
    """State attributes for vacuum entities."""

    FAN_SPEED = "fan_speed"


class VacuumEntityFeature(IntFlag):
    """Supported features of the vacuum entity."""

    TURN_ON = 1  # Deprecated, not supported by StateVacuumEntity
    TURN_OFF = 2  # Deprecated, not supported by StateVacuumEntity
    PAUSE = 4
    STOP = 8
    RETURN_HOME = 16
    FAN_SPEED = 32
    STATUS = 128  # Deprecated, not supported by StateVacuumEntity
    SEND_COMMAND = 256
    LOCATE = 512
    CLEAN_SPOT = 1024
    MAP = 2048
    STATE = 4096  # Must be set by vacuum platforms derived from StateVacuumEntity
    START = 8192
    CLEAN_AREA = 16384
    ROOM_SETTINGS = 32768  # Requires CLEAN_AREA


class VacuumService(StrEnum):
    """Store keys for vacuum services."""

    CLEAN_AREA = "clean_area"
    CLEAN_SPOT = "clean_spot"
    LOCATE = "locate"
    PAUSE = "pause"
    RETURN_TO_BASE = "return_to_base"
    SEND_COMMAND = "send_command"
    SET_FAN_SPEED = "set_fan_speed"
    START = "start"
    STOP = "stop"


class VacuumServiceArgument(StrEnum):
    """Store keys for vacuum service arguments."""

    CLEANING_AREA_ID = "cleaning_area_id"
    COMMAND = "command"
    FAN_SPEED = "fan_speed"
    PARAMS = "params"


_DEPRECATED_ATTR_FAN_SPEED = DeprecatedConstant(
    VacuumServiceArgument.FAN_SPEED,
    "VacuumServiceArgument.FAN_SPEED or VacuumEntityStateAttribute.FAN_SPEED",
    "2028.2.0",
)
_DEPRECATED_ATTR_PARAMS = DeprecatedConstantEnum(
    VacuumServiceArgument.PARAMS, "2028.2.0"
)
_DEPRECATED_SERVICE_CLEAN_AREA = DeprecatedConstantEnum(
    VacuumService.CLEAN_AREA, "2028.2.0"
)
_DEPRECATED_SERVICE_CLEAN_SPOT = DeprecatedConstantEnum(
    VacuumService.CLEAN_SPOT, "2028.2.0"
)
_DEPRECATED_SERVICE_LOCATE = DeprecatedConstantEnum(VacuumService.LOCATE, "2028.2.0")
_DEPRECATED_SERVICE_PAUSE = DeprecatedConstantEnum(VacuumService.PAUSE, "2028.2.0")
_DEPRECATED_SERVICE_RETURN_TO_BASE = DeprecatedConstantEnum(
    VacuumService.RETURN_TO_BASE, "2028.2.0"
)
_DEPRECATED_SERVICE_SEND_COMMAND = DeprecatedConstantEnum(
    VacuumService.SEND_COMMAND, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_FAN_SPEED = DeprecatedConstantEnum(
    VacuumService.SET_FAN_SPEED, "2028.2.0"
)
_DEPRECATED_SERVICE_START = DeprecatedConstantEnum(VacuumService.START, "2028.2.0")
_DEPRECATED_SERVICE_STOP = DeprecatedConstantEnum(VacuumService.STOP, "2028.2.0")

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
