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

    from .entity import SelectEntity

DOMAIN: Final = "select"
DATA_COMPONENT: HassKey[EntityComponent[SelectEntity]] = HassKey(DOMAIN)


class SelectEntityCapabilityAttribute(StrEnum):
    """Capability attributes for select entities."""

    OPTIONS = "options"


CONF_CYCLE = "cycle"
CONF_OPTION = "option"


class SelectService(StrEnum):
    """Store keys for select services."""

    SELECT_FIRST = "select_first"
    SELECT_LAST = "select_last"
    SELECT_NEXT = "select_next"
    SELECT_OPTION = "select_option"
    SELECT_PREVIOUS = "select_previous"


class SelectServiceArgument(StrEnum):
    """Store keys for select service arguments."""

    CYCLE = "cycle"
    OPTION = "option"


_DEPRECATED_ATTR_CYCLE = DeprecatedConstantEnum(SelectServiceArgument.CYCLE, "2028.2.0")
_DEPRECATED_ATTR_OPTIONS = DeprecatedConstantEnum(
    SelectEntityCapabilityAttribute.OPTIONS, "2028.2.0"
)
_DEPRECATED_SERVICE_SELECT_FIRST = DeprecatedConstantEnum(
    SelectService.SELECT_FIRST, "2028.2.0"
)
_DEPRECATED_SERVICE_SELECT_LAST = DeprecatedConstantEnum(
    SelectService.SELECT_LAST, "2028.2.0"
)
_DEPRECATED_SERVICE_SELECT_NEXT = DeprecatedConstantEnum(
    SelectService.SELECT_NEXT, "2028.2.0"
)
_DEPRECATED_SERVICE_SELECT_PREVIOUS = DeprecatedConstantEnum(
    SelectService.SELECT_PREVIOUS, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
