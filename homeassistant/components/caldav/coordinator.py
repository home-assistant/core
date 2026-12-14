"""Data update coordinator for caldav."""

from datetime import date, datetime, time, timedelta
import logging
import re
from typing import TYPE_CHECKING, cast, override

from caldav.calendarobjectresource import CalendarObjectResource
from caldav.collection import Calendar
from caldav.lib.error import DAVError
from caldav.lib.http_sync import requests as caldav_requests

from homeassistant.components.calendar import (
    CalendarEvent,
    CalendarEventStatus,
    extract_offset,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import get_attr_value

if TYPE_CHECKING:
    from . import CalDavConfigEntry

_LOGGER = logging.getLogger(__name__)

MIN_TIME_BETWEEN_UPDATES = timedelta(minutes=15)
OFFSET = "!!"


def _get_status(vevent: CalendarObjectResource) -> CalendarEventStatus | None:
    """Return the rfc5545 STATUS of a VEVENT, if a calendar entity reports it.

    Cancelled events never reach this, they are filtered out before an event is
    built. Anything else outside the supported set is dropped: rfc5545 also
    permits iana-tokens and x-names here, which a consumer cannot interpret.
    """
    if (value := get_attr_value(vevent, "status")) is None:
        return None
    try:
        return CalendarEventStatus(value.lower())
    except ValueError:
        _LOGGER.debug("Ignoring unsupported event status %s", value)
        return None


def _is_cancelled(vevent: CalendarObjectResource) -> bool:
    """Return whether a VEVENT has been called off.

    rfc5545 keeps a cancelled event in the calendar rather than deleting it, so
    a calendar has to be read to find out. A calendar entity does not return
    such events.
    """
    value = get_attr_value(vevent, "status")
    return value is not None and value.lower() == "cancelled"


def _prefer_iana_timezone(value: datetime) -> datetime:
    """Use the IANA rules for a TZID instead of the embedded VTIMEZONE.

    Calendar clients embed a VTIMEZONE block in the ICS. It can carry outdated
    rules, for example after a region changes its time zone permanently, while
    the TZID still names an IANA zone that Home Assistant knows correctly.
    """
    if (
        value.tzinfo is not None
        and (tzid := getattr(value.tzinfo, "_tzid", None))
        and (zone := dt_util.get_time_zone(tzid))
    ):
        return value.replace(tzinfo=zone)
    return value


class CalDavUpdateCoordinator(DataUpdateCoordinator[CalendarEvent | None]):
    """Class to utilize the calendar dav client object to get next event."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: CalDavConfigEntry | None,
        calendar: Calendar,
        calendar_name: str | None,
        days: int,
        include_all_day: bool,
        search: str | None,
    ) -> None:
        """Set up how we are going to search the WebDav calendar."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"CalDAV {calendar_name}",
            update_interval=MIN_TIME_BETWEEN_UPDATES,
        )
        self.calendar = calendar
        self.calendar_name = calendar_name
        self.days = days
        self.include_all_day = include_all_day
        self.search = search
        self.offset: timedelta | None = None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Get all events in a specific time frame."""
        try:
            return await hass.async_add_executor_job(
                self._get_events, start_date, end_date
            )
        except (
            caldav_requests.exceptions.ConnectionError,
            caldav_requests.exceptions.Timeout,
            DAVError,
        ) as err:
            raise HomeAssistantError(f"CalDAV fetch error: {err}") from err

    def _get_events(
        self, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Fetch and parse events in a specific time frame."""
        vevent_list = cast(
            list[CalendarObjectResource],
            self.calendar.search(
                start=start_date,
                end=end_date,
                event=True,
                expand=True,
            ),
        )
        event_list = []
        for event in vevent_list:
            if not hasattr(event.vobject_instance, "vevent"):
                _LOGGER.warning("Skipped event with missing 'vevent' property")
                continue
            vevent = event.vobject_instance.vevent
            if not self.is_matching(vevent, self.search):
                continue
            if _is_cancelled(vevent):
                continue
            event_list.append(
                CalendarEvent(
                    summary=get_attr_value(vevent, "summary") or "",
                    start=self.to_local(vevent.dtstart.value),
                    end=self.to_local(self.get_end_date(vevent)),
                    location=get_attr_value(vevent, "location"),
                    description=get_attr_value(vevent, "description"),
                    uid=get_attr_value(vevent, "uid"),
                    recurrence_id=(
                        str(v)
                        if (v := get_attr_value(vevent, "recurrence_id")) is not None
                        else None
                    ),
                    status=_get_status(vevent),
                )
            )

        # Sort by timestamp, as datetimes in the same time zone are compared by
        # wall time, which puts events in the wrong order when clocks fall back
        event_list.sort(key=lambda event: event.start_datetime_local.timestamp())
        return event_list

    @override
    async def _async_update_data(self) -> CalendarEvent | None:
        """Get the latest data."""
        start_of_today = dt_util.start_of_local_day()
        start_of_tomorrow = dt_util.start_of_local_day() + timedelta(days=self.days)

        event, offset = await self.hass.async_add_executor_job(
            self._get_next_event, start_of_today, start_of_tomorrow
        )
        self.offset = offset
        return event

    def _get_next_event(
        self, start_of_today: datetime, start_of_tomorrow: datetime
    ) -> tuple[CalendarEvent | None, timedelta | None]:
        """Fetch and parse the next matching event."""
        # We have to retrieve the results for the whole day as the server
        # won't return events that have already started
        results = cast(
            list[CalendarObjectResource],
            self.calendar.search(
                start=start_of_today,
                end=start_of_tomorrow,
                event=True,
                expand=True,
            ),
        )

        # Create new events for each recurrence of an event that happens today.
        # For recurring events, some servers return the original
        # event with recurrence rules
        # and they would not be properly parsed using their original start/end dates.
        new_events: list[CalendarObjectResource] = []
        for event in results:
            if not hasattr(event.vobject_instance, "vevent"):
                _LOGGER.warning("Skipped event with missing 'vevent' property")
                continue

            vevent = event.vobject_instance.vevent
            all_day = self.is_all_day(vevent)

            original_start = vevent.dtstart.value
            original_end = self.get_end_date(vevent)
            duration = original_end - original_start

            if not all_day:
                normalized_start = _prefer_iana_timezone(original_start)
                normalized_end = _prefer_iana_timezone(original_end)

                vevent.dtstart.value = normalized_start
                if hasattr(vevent, "dtend"):
                    vevent.dtend.value = normalized_end
                for prop_name in ("exdate", "rdate"):
                    for prop in getattr(vevent, f"{prop_name}_list", []):
                        prop.value = [
                            _prefer_iana_timezone(dt)
                            if isinstance(dt, datetime)
                            else dt
                            for dt in prop.value
                        ]

                duration = normalized_end - normalized_start

            for start_dt in vevent.getrruleset() or []:
                if all_day:
                    start_dt = start_dt.date()
                    _start_of_today = start_of_today.date()
                    _start_of_tomorrow = start_of_tomorrow.date()
                else:
                    _start_of_today = start_of_today
                    _start_of_tomorrow = start_of_tomorrow

                if _start_of_today <= start_dt < _start_of_tomorrow:
                    new_event = event.copy()
                    new_vevent = new_event.vobject_instance.vevent

                    if hasattr(new_vevent, "dtend"):
                        new_vevent.dtend.value = start_dt + duration

                    new_vevent.dtstart.value = start_dt
                    new_events.append(new_event)

                elif _start_of_tomorrow <= start_dt:
                    break
        vevents = [
            event.vobject_instance.vevent
            for event in results + new_events
            if hasattr(event.vobject_instance, "vevent")
        ]

        # dtstart can be a date or datetime depending if the event lasts a
        # whole day. Convert everything to datetime to be able to sort it
        vevents.sort(key=lambda x: self.to_datetime(x.dtstart.value))

        vevent = next(
            (
                vevent
                for vevent in vevents
                if (
                    self.is_matching(vevent, self.search)
                    and (not self.is_all_day(vevent) or self.include_all_day)
                    and not self.is_over(vevent)
                    and not _is_cancelled(vevent)
                )
            ),
            None,
        )

        # If no matching event could be found
        if vevent is None:
            _LOGGER.debug(
                "No matching event found in the %d results for %s",
                len(vevents),
                self.calendar_name,
            )
            return None, None

        # Populate the entity attributes with the event values
        (summary, offset) = extract_offset(
            get_attr_value(vevent, "summary") or "", OFFSET
        )
        next_event = CalendarEvent(
            summary=summary,
            start=self.to_local(vevent.dtstart.value),
            end=self.to_local(self.get_end_date(vevent)),
            location=get_attr_value(vevent, "location"),
            description=get_attr_value(vevent, "description"),
            uid=get_attr_value(vevent, "uid"),
            recurrence_id=(
                str(v)
                if (v := get_attr_value(vevent, "recurrence_id")) is not None
                else None
            ),
            status=_get_status(vevent),
        )
        return next_event, offset

    @staticmethod
    def is_matching(vevent, search):
        """Return if the event matches the filter criteria."""
        if search is None:
            return True

        pattern = re.compile(search)
        return (
            (hasattr(vevent, "summary") and pattern.match(vevent.summary.value))
            or (hasattr(vevent, "location") and pattern.match(vevent.location.value))
            or (
                hasattr(vevent, "description")
                and pattern.match(vevent.description.value)
            )
        )

    @staticmethod
    def is_all_day(vevent):
        """Return if the event last the whole day."""
        return not isinstance(vevent.dtstart.value, datetime)

    @staticmethod
    def is_over(vevent):
        """Return if the event is over."""
        return dt_util.now() >= CalDavUpdateCoordinator.to_datetime(
            CalDavUpdateCoordinator.get_end_date(vevent)
        )

    @staticmethod
    def to_datetime(obj):
        """Return a datetime."""
        if isinstance(obj, datetime):
            return CalDavUpdateCoordinator.to_local(obj)
        return datetime.combine(obj, time.min).replace(
            tzinfo=dt_util.get_default_time_zone()
        )

    @staticmethod
    def to_local(obj: datetime | date) -> datetime | date:
        """Return a datetime as a local datetime, leaving dates unchanged.

        This handles giving floating times a timezone for comparison
        with all day events and dropping the custom timezone object
        used by the caldav client and dateutil so the datetime can be copied.
        """
        if isinstance(obj, datetime):
            return dt_util.as_local(_prefer_iana_timezone(obj))
        return obj

    @staticmethod
    def get_end_date(obj):
        """Return the end datetime as determined by dtend or duration."""
        if hasattr(obj, "dtend"):
            enddate = obj.dtend.value
        elif hasattr(obj, "duration"):
            enddate = obj.dtstart.value + obj.duration.value
        else:
            enddate = obj.dtstart.value + timedelta(days=1)

        # End date for an all day event is exclusive. This fixes the case where
        # an all day event has a start and end values are the same, or the event
        # has a zero duration.
        if not isinstance(enddate, datetime) and obj.dtstart.value == enddate:
            enddate += timedelta(days=1)

        return enddate
