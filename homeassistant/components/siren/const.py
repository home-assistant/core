"""Constants for the siren component."""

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

    from .entity import SirenEntity

DOMAIN: Final = "siren"

DATA_COMPONENT: HassKey[EntityComponent[SirenEntity]] = HassKey(DOMAIN)


class SirenEntityCapabilityAttribute(StrEnum):
    """Capability attributes for siren entities."""

    AVAILABLE_TONES = "available_tones"


class SirenEntityFeature(IntFlag):
    """Supported features of the siren entity."""

    TURN_ON = 1
    TURN_OFF = 2
    TONES = 4
    VOLUME_SET = 8
    DURATION = 16


class SirenService(StrEnum):
    """Store keys for siren services."""

    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class SirenServiceArgument(StrEnum):
    """Store keys for siren service arguments."""

    DURATION = "duration"
    TONE = "tone"
    VOLUME_LEVEL = "volume_level"


_DEPRECATED_ATTR_AVAILABLE_TONES = DeprecatedConstantEnum(
    SirenEntityCapabilityAttribute.AVAILABLE_TONES, "2028.2.0"
)
_DEPRECATED_ATTR_DURATION = DeprecatedConstantEnum(
    SirenServiceArgument.DURATION, "2028.2.0"
)
_DEPRECATED_ATTR_TONE = DeprecatedConstantEnum(SirenServiceArgument.TONE, "2028.2.0")
_DEPRECATED_ATTR_VOLUME_LEVEL = DeprecatedConstantEnum(
    SirenServiceArgument.VOLUME_LEVEL, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
