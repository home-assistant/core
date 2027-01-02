"""Constants for the remote component."""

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

    from .entity import RemoteEntity

DOMAIN: Final = "remote"
DATA_COMPONENT: HassKey[EntityComponent[RemoteEntity]] = HassKey(DOMAIN)

SERVICE_SYNC = "sync"

DEFAULT_NUM_REPEATS = 1
DEFAULT_DELAY_SECS = 0.4
DEFAULT_HOLD_SECS = 0


class RemoteEntityStateAttribute(StrEnum):
    """State attributes for remote entities."""

    ACTIVITY_LIST = "activity_list"
    CURRENT_ACTIVITY = "current_activity"


class RemoteEntityFeature(IntFlag):
    """Supported features of the remote entity."""

    LEARN_COMMAND = 1
    DELETE_COMMAND = 2
    ACTIVITY = 4


class RemoteService(StrEnum):
    """Store keys for remote services."""

    DELETE_COMMAND = "delete_command"
    LEARN_COMMAND = "learn_command"
    SEND_COMMAND = "send_command"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class RemoteServiceArgument(StrEnum):
    """Store keys for remote service arguments."""

    ACTIVITY = "activity"
    ALTERNATIVE = "alternative"
    COMMAND = "command"
    COMMAND_TYPE = "command_type"
    DELAY_SECS = "delay_secs"
    DEVICE = "device"
    HOLD_SECS = "hold_secs"
    NUM_REPEATS = "num_repeats"
    TIMEOUT = "timeout"


_DEPRECATED_ATTR_ACTIVITY = DeprecatedConstantEnum(
    RemoteServiceArgument.ACTIVITY, "2028.2.0"
)
_DEPRECATED_ATTR_ACTIVITY_LIST = DeprecatedConstantEnum(
    RemoteEntityStateAttribute.ACTIVITY_LIST, "2028.2.0"
)
_DEPRECATED_ATTR_ALTERNATIVE = DeprecatedConstantEnum(
    RemoteServiceArgument.ALTERNATIVE, "2028.2.0"
)
_DEPRECATED_ATTR_COMMAND_TYPE = DeprecatedConstantEnum(
    RemoteServiceArgument.COMMAND_TYPE, "2028.2.0"
)
_DEPRECATED_ATTR_CURRENT_ACTIVITY = DeprecatedConstantEnum(
    RemoteEntityStateAttribute.CURRENT_ACTIVITY, "2028.2.0"
)
_DEPRECATED_ATTR_DELAY_SECS = DeprecatedConstantEnum(
    RemoteServiceArgument.DELAY_SECS, "2028.2.0"
)
_DEPRECATED_ATTR_DEVICE = DeprecatedConstantEnum(
    RemoteServiceArgument.DEVICE, "2028.2.0"
)
_DEPRECATED_ATTR_HOLD_SECS = DeprecatedConstantEnum(
    RemoteServiceArgument.HOLD_SECS, "2028.2.0"
)
_DEPRECATED_ATTR_NUM_REPEATS = DeprecatedConstantEnum(
    RemoteServiceArgument.NUM_REPEATS, "2028.2.0"
)
_DEPRECATED_ATTR_TIMEOUT = DeprecatedConstantEnum(
    RemoteServiceArgument.TIMEOUT, "2028.2.0"
)
_DEPRECATED_SERVICE_DELETE_COMMAND = DeprecatedConstantEnum(
    RemoteService.DELETE_COMMAND, "2028.2.0"
)
_DEPRECATED_SERVICE_LEARN_COMMAND = DeprecatedConstantEnum(
    RemoteService.LEARN_COMMAND, "2028.2.0"
)
_DEPRECATED_SERVICE_SEND_COMMAND = DeprecatedConstantEnum(
    RemoteService.SEND_COMMAND, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
