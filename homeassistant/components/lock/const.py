"""Constants for the lock entity platform."""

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

    from .entity import LockEntity

DOMAIN: Final = "lock"
DATA_COMPONENT: HassKey[EntityComponent[LockEntity]] = HassKey(DOMAIN)

CONF_DEFAULT_CODE = "default_code"


class LockEntityStateAttribute(StrEnum):
    """State attributes for lock entities."""

    CHANGED_BY = "changed_by"
    CODE_FORMAT = "code_format"


class LockState(StrEnum):
    """State of lock entities."""

    JAMMED = "jammed"
    OPENING = "opening"
    LOCKING = "locking"
    OPEN = "open"
    UNLOCKING = "unlocking"
    LOCKED = "locked"
    UNLOCKED = "unlocked"


class LockEntityFeature(IntFlag):
    """Supported features of the lock entity."""

    OPEN = 1


class LockService(StrEnum):
    """Store keys for lock services."""

    LOCK = "lock"
    OPEN = "open"
    UNLOCK = "unlock"


class LockServiceArgument(StrEnum):
    """Store keys for lock service arguments."""

    CODE = "code"


_DEPRECATED_ATTR_CHANGED_BY = DeprecatedConstantEnum(
    LockEntityStateAttribute.CHANGED_BY, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
