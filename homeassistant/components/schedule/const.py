"""Constants for the schedule integration."""

from enum import StrEnum
from functools import partial
import logging
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from . import ScheduleData

DOMAIN: Final = "schedule"
LOGGER = logging.getLogger(__package__)

DATA_SCHEDULE: HassKey[ScheduleData] = HassKey(DOMAIN)


class ScheduleEntityCapabilityAttribute(StrEnum):
    """Capability attributes for schedule entities."""

    EDITABLE = "editable"


class ScheduleEntityStateAttribute(StrEnum):
    """State attributes for schedule entities."""

    NEXT_EVENT = "next_event"


CONF_DATA: Final = "data"
CONF_FRIDAY: Final = "friday"
CONF_FROM: Final = "from"
CONF_MONDAY: Final = "monday"
CONF_SATURDAY: Final = "saturday"
CONF_SUNDAY: Final = "sunday"
CONF_THURSDAY: Final = "thursday"
CONF_TO: Final = "to"
CONF_TUESDAY: Final = "tuesday"
CONF_WEDNESDAY: Final = "wednesday"
CONF_ALL_DAYS: Final = {
    CONF_MONDAY,
    CONF_TUESDAY,
    CONF_WEDNESDAY,
    CONF_THURSDAY,
    CONF_FRIDAY,
    CONF_SATURDAY,
    CONF_SUNDAY,
}

WEEKDAY_TO_CONF: Final = {
    0: CONF_MONDAY,
    1: CONF_TUESDAY,
    2: CONF_WEDNESDAY,
    3: CONF_THURSDAY,
    4: CONF_FRIDAY,
    5: CONF_SATURDAY,
    6: CONF_SUNDAY,
}

_DEPRECATED_ATTR_NEXT_EVENT = DeprecatedConstantEnum(
    ScheduleEntityStateAttribute.NEXT_EVENT, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
