"""Constants for the input_select integration."""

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
    from . import InputSelectData

DOMAIN: Final = "input_select"

DATA_INPUT_SELECT: HassKey[InputSelectData] = HassKey(DOMAIN)

CONF_INITIAL = "initial"


class InputSelectEntityStateAttribute(StrEnum):
    """State attributes for input select entities."""

    EDITABLE = "editable"


class InputSelectService(StrEnum):
    """Store keys for input select services."""

    RELOAD = "reload"
    SELECT_FIRST = "select_first"
    SELECT_LAST = "select_last"
    SELECT_NEXT = "select_next"
    SELECT_OPTION = "select_option"
    SELECT_PREVIOUS = "select_previous"
    SET_OPTIONS = "set_options"


class InputSelectServiceArgument(StrEnum):
    """Store keys for input select service arguments."""

    CYCLE = "cycle"
    OPTION = "option"
    OPTIONS = "options"


_DEPRECATED_SERVICE_SET_OPTIONS = DeprecatedConstantEnum(
    InputSelectService.SET_OPTIONS, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
