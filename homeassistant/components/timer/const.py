"""Constants for the timer integration."""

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
    from . import TimerData

DOMAIN: Final = "timer"

ENTITY_ID_FORMAT = DOMAIN + ".{}"

DATA_TIMER: HassKey[TimerData] = HassKey(DOMAIN)

DEFAULT_DURATION: Final = 0
DEFAULT_RESTORE = False

ATTR_FINISHED_AT = "finished_at"

CONF_DURATION = "duration"
CONF_RESTORE = "restore"

STATUS_IDLE = "idle"
STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"

EVENT_TIMER_FINISHED = "timer.finished"
EVENT_TIMER_CANCELLED = "timer.cancelled"
EVENT_TIMER_CHANGED = "timer.changed"
EVENT_TIMER_STARTED = "timer.started"
EVENT_TIMER_RESTARTED = "timer.restarted"
EVENT_TIMER_PAUSED = "timer.paused"


class TimerEntityStateAttribute(StrEnum):
    """State attributes for timer entities."""

    DURATION = "duration"
    EDITABLE = "editable"
    LAST_TRANSITION = "last_transition"
    FINISHES_AT = "finishes_at"
    REMAINING = "remaining"
    RESTORE = "restore"


class TimerService(StrEnum):
    """Store keys for timer services."""

    CANCEL = "cancel"
    CHANGE = "change"
    FINISH = "finish"
    PAUSE = "pause"
    RELOAD = "reload"
    START = "start"


class TimerServiceArgument(StrEnum):
    """Store keys for timer service arguments."""

    DURATION = "duration"


_DEPRECATED_SERVICE_CANCEL = DeprecatedConstantEnum(TimerService.CANCEL, "2028.2.0")
_DEPRECATED_SERVICE_CHANGE = DeprecatedConstantEnum(TimerService.CHANGE, "2028.2.0")
_DEPRECATED_SERVICE_FINISH = DeprecatedConstantEnum(TimerService.FINISH, "2028.2.0")
_DEPRECATED_SERVICE_PAUSE = DeprecatedConstantEnum(TimerService.PAUSE, "2028.2.0")
_DEPRECATED_SERVICE_START = DeprecatedConstantEnum(TimerService.START, "2028.2.0")

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
