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

    from .entity import TimeEntity

DOMAIN: Final = "time"
DATA_COMPONENT: HassKey[EntityComponent[TimeEntity]] = HassKey(DOMAIN)


class TimeService(StrEnum):
    """Store keys for time services."""

    SET_VALUE = "set_value"


class TimeServiceArgument(StrEnum):
    """Store keys for time service arguments."""

    TIME = "time"


_DEPRECATED_SERVICE_SET_VALUE = DeprecatedConstantEnum(
    TimeService.SET_VALUE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
