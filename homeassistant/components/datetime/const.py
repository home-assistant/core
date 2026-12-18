"""Provides the constants needed for the component."""

from enum import StrEnum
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

    from .entity import DateTimeEntity

DOMAIN: Final = "datetime"
DATA_COMPONENT: HassKey[EntityComponent[DateTimeEntity]] = HassKey(DOMAIN)


class DateTimeService(StrEnum):
    """Store keys for datetime services."""

    SET_VALUE = "set_value"


class DateTimeServiceArgument(StrEnum):
    """Store keys for datetime service arguments."""

    DATETIME = "datetime"


_DEPRECATED_ATTR_DATETIME = DeprecatedConstantEnum(
    DateTimeServiceArgument.DATETIME, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_VALUE = DeprecatedConstantEnum(
    DateTimeService.SET_VALUE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
