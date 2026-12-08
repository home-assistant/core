"""Constants for calendar components."""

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

    from .entity import CalendarEntity

DOMAIN: Final = "calendar"

DATA_COMPONENT: HassKey[EntityComponent[CalendarEntity]] = HassKey(DOMAIN)

EVENT_LISTENER_DEBOUNCE_COOLDOWN = 1.0  # seconds


class CalendarEntityStateAttribute(StrEnum):
    """State attributes for calendar entities."""

    MESSAGE = "message"
    ALL_DAY = "all_day"
    START_TIME = "start_time"
    END_TIME = "end_time"
    LOCATION = "location"
    DESCRIPTION = "description"


class CalendarEntityFeature(IntFlag):
    """Supported features of the calendar entity."""

    CREATE_EVENT = 1
    DELETE_EVENT = 2
    UPDATE_EVENT = 4


class CalendarEventStatus(StrEnum):
    """Status of a calendar event.

    A subset of the statuses defined by the rfc5545 STATUS property: a calendar
    entity does not return cancelled events, so that value is not represented
    here.

    An event without a status is not the same as a confirmed event: it means
    the calendar did not report one, either because the source does not
    support it or because the integration does not read it yet.
    """

    CONFIRMED = "confirmed"
    TENTATIVE = "tentative"


# rfc5545 fields
EVENT_UID = "uid"
EVENT_START = "dtstart"
EVENT_END = "dtend"
EVENT_SUMMARY = "summary"
EVENT_DESCRIPTION = "description"
EVENT_LOCATION = "location"
EVENT_RECURRENCE_ID = "recurrence_id"
EVENT_RECURRENCE_RANGE = "recurrence_range"
EVENT_RRULE = "rrule"
EVENT_STATUS = "status"

# Service call fields
EVENT_START_DATE = "start_date"
EVENT_END_DATE = "end_date"
EVENT_START_DATETIME = "start_date_time"
EVENT_END_DATETIME = "end_date_time"
EVENT_IN = "in"
EVENT_IN_DAYS = "days"
EVENT_IN_WEEKS = "weeks"
EVENT_TIME_FIELDS = {
    EVENT_START_DATE,
    EVENT_END_DATE,
    EVENT_START_DATETIME,
    EVENT_END_DATETIME,
    EVENT_IN,
}
EVENT_TYPES = "event_types"
EVENT_DURATION = "duration"

# Fields for the list events service
LIST_EVENT_FIELDS = {
    "start",
    "end",
    EVENT_SUMMARY,
    EVENT_DESCRIPTION,
    EVENT_LOCATION,
    EVENT_STATUS,
}


class CalendarService(StrEnum):
    """Store keys for calendar services."""

    CREATE_EVENT = "create_event"
    GET_EVENTS = "get_events"


class CalendarServiceArgument(StrEnum):
    """Store keys for calendar service arguments."""

    DESCRIPTION = "description"
    DURATION = "duration"
    END_DATE = "end_date"
    END_DATE_TIME = "end_date_time"
    IN = "in"
    LOCATION = "location"
    START_DATE = "start_date"
    START_DATE_TIME = "start_date_time"
    SUMMARY = "summary"


_DEPRECATED_CREATE_EVENT_SERVICE = DeprecatedConstantEnum(
    CalendarService.CREATE_EVENT, "2028.2.0"
)
_DEPRECATED_SERVICE_GET_EVENTS = DeprecatedConstantEnum(
    CalendarService.GET_EVENTS, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
