"""Constants for the counter integration."""

from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .entity import Counter

DOMAIN: Final = "counter"

ENTITY_ID_FORMAT = DOMAIN + ".{}"

CONF_INITIAL = "initial"
CONF_RESTORE = "restore"
CONF_STEP = "step"

DATA_COMPONENT: HassKey[EntityComponent[Counter]] = HassKey(DOMAIN)


class CounterEntityStateAttribute(StrEnum):
    """State attributes for counter entities."""

    EDITABLE = "editable"
    INITIAL = "initial"
    STEP = "step"
    MINIMUM = "minimum"
    MAXIMUM = "maximum"


class CounterService(StrEnum):
    """Store keys for counter services."""

    DECREMENT = "decrement"
    INCREMENT = "increment"
    RESET = "reset"
    SET_VALUE = "set_value"


class CounterServiceArgument(StrEnum):
    """Store keys for counter service arguments."""

    VALUE = "value"


_DEPRECATED_SERVICE_DECREMENT = DeprecatedConstantEnum(
    CounterService.DECREMENT, "2028.2.0"
)
_DEPRECATED_SERVICE_INCREMENT = DeprecatedConstantEnum(
    CounterService.INCREMENT, "2028.2.0"
)
_DEPRECATED_SERVICE_RESET = DeprecatedConstantEnum(CounterService.RESET, "2028.2.0")
_DEPRECATED_SERVICE_SET_VALUE = DeprecatedConstantEnum(
    CounterService.SET_VALUE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
