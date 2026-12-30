"""Constants for the script integration."""

from enum import StrEnum
from functools import partial
import logging

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)

DOMAIN = "script"

CONF_ADVANCED = "advanced"
CONF_EXAMPLE = "example"
CONF_FIELDS = "fields"
CONF_REQUIRED = "required"
CONF_TRACE = "trace"

ENTITY_ID_FORMAT = DOMAIN + ".{}"

ATTR_ENTITY_ID = "entity_id"
ATTR_NAME = "name"

EVENT_SCRIPT_STARTED = "script_started"

LOGGER = logging.getLogger(__package__)


class ScriptEntityStateAttribute(StrEnum):
    """State attributes for script entities."""

    LAST_TRIGGERED = "last_triggered"
    MODE = "mode"
    CURRENT = "current"
    MAX = "max"
    LAST_ACTION = "last_action"


class ScriptService(StrEnum):
    """Store keys for script services."""

    RELOAD = "reload"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class ScriptServiceArgument(StrEnum):
    """Store keys for script service arguments."""

    VARIABLES = "variables"


_DEPRECATED_ATTR_LAST_TRIGGERED = DeprecatedConstantEnum(
    ScriptEntityStateAttribute.LAST_TRIGGERED, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
