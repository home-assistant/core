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

    from .entity import TextEntity

DOMAIN: Final = "text"
DATA_COMPONENT: HassKey[EntityComponent[TextEntity]] = HassKey(DOMAIN)


class TextEntityCapabilityAttribute(StrEnum):
    """Capability attributes for text entities."""

    MODE = "mode"
    MIN = "min"
    MAX = "max"
    PATTERN = "pattern"


class TextMode(StrEnum):
    """Modes for text entities."""

    PASSWORD = "password"
    TEXT = "text"


class TextService(StrEnum):
    """Store keys for text services."""

    SET_VALUE = "set_value"


class TextServiceArgument(StrEnum):
    """Store keys for text service arguments."""

    VALUE = "value"


_DEPRECATED_ATTR_MAX = DeprecatedConstantEnum(
    TextEntityCapabilityAttribute.MAX, "2028.2.0"
)
_DEPRECATED_ATTR_MIN = DeprecatedConstantEnum(
    TextEntityCapabilityAttribute.MIN, "2028.2.0"
)
_DEPRECATED_ATTR_PATTERN = DeprecatedConstantEnum(
    TextEntityCapabilityAttribute.PATTERN, "2028.2.0"
)
_DEPRECATED_ATTR_VALUE = DeprecatedConstantEnum(TextServiceArgument.VALUE, "2028.2.0")
_DEPRECATED_SERVICE_SET_VALUE = DeprecatedConstantEnum(
    TextService.SET_VALUE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
