"""Constants for the input_number integration."""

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
    from . import InputNumberData

DOMAIN: Final = "input_number"

DATA_INPUT_NUMBER: HassKey[InputNumberData] = HassKey(DOMAIN)

CONF_INITIAL = "initial"
CONF_MIN = "min"
CONF_MAX = "max"
CONF_STEP = "step"


class InputNumberEntityStateAttribute(StrEnum):
    """State attributes for input number entities."""

    INITIAL = "initial"
    EDITABLE = "editable"


class InputNumberService(StrEnum):
    """Store keys for input number services."""

    DECREMENT = "decrement"
    INCREMENT = "increment"
    RELOAD = "reload"
    SET_VALUE = "set_value"


class InputNumberServiceArgument(StrEnum):
    """Store keys for input number service arguments."""

    VALUE = "value"


_DEPRECATED_ATTR_VALUE = DeprecatedConstantEnum(
    InputNumberServiceArgument.VALUE, "2028.2.0"
)
_DEPRECATED_SERVICE_DECREMENT = DeprecatedConstantEnum(
    InputNumberService.DECREMENT, "2028.2.0"
)
_DEPRECATED_SERVICE_INCREMENT = DeprecatedConstantEnum(
    InputNumberService.INCREMENT, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_VALUE = DeprecatedConstantEnum(
    InputNumberService.SET_VALUE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
