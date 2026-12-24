"""Constants for the input_text integration."""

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
    from . import InputTextData

DOMAIN: Final = "input_text"

DATA_INPUT_TEXT: HassKey[InputTextData] = HassKey(DOMAIN)

CONF_VALUE: Final = "value"

CONF_INITIAL = "initial"
CONF_MIN = "min"
CONF_MAX = "max"
CONF_PATTERN = "pattern"


class InputTextEntityStateAttribute(StrEnum):
    """State attributes for input text entities."""

    EDITABLE = "editable"


class InputTextService(StrEnum):
    """Store keys for input text services."""

    RELOAD = "reload"
    SET_VALUE = "set_value"


class InputTextServiceArgument(StrEnum):
    """Store keys for input text service arguments."""

    VALUE = "value"


_DEPRECATED_ATTR_VALUE = DeprecatedConstantEnum(
    InputTextServiceArgument.VALUE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_VALUE = DeprecatedConstantEnum(
    InputTextService.SET_VALUE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
