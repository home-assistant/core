"""Data update coordinator for caldav."""

import asyncio
from datetime import date, datetime, time, timedelta
import logging
import re
from time import monotonic
from typing import TYPE_CHECKING, cast, override

from caldav.calendarobjectresource import CalendarObjectResource
from caldav.collection import Calendar, SynchronizableCalendarObjectCollection
from caldav.elements import dav
from caldav.lib.error import DAVError, RateLimitError
from caldav.lib.http_sync import requests as caldav_requests

from homeassistant.components.calendar import (
    CalendarEvent,
    CalendarEventStatus,
    extract_offset,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import get_attr_value

if TYPE_CHECKING:
    from . import CalDavConfigEntry

_LOGGER = logging.getLogger(__name__)

MIN_TIME_BETWEEN_UPDATES = timedelta(minutes=15)
RECONCILE_INTERVAL = timedelta(hours=1)
# The DAV client can propagate an XML syntax error for malformed responses.
FETCH_ERRORS = (caldav_requests.exceptions.RequestException, DAVError, SyntaxError)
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
        self._sync_token: str | None = None
        self._check_sync = entry is not None
        self._window: tuple[date, timedelta | None] | None = None
        self._refresh_at = 0.0
        self._range_retry_at = 0.0
        self._retry_at = 0.0
        # A slow subscription snapshot must not arrive after a newer revision.
        self._read_lock = asyncio.Lock()

    async def async_refresh_after_write(self) -> None:
        """Refresh even if the server has not advanced its token yet."""
        self._refresh_at = 0.0
        await self.async_refresh()

    def _backoff(self, err: RateLimitError) -> float:
        """Share a server's Retry-After between scheduled and subscribed reads."""
        delay = max(
            MIN_TIME_BETWEEN_UPDATES.total_seconds(), err.retry_after_seconds or 0
        )
        self._retry_at = max(self._retry_at, monotonic() + delay)
        return delay

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Get all events in a specific time frame."""
        async with self._read_lock:
            if self._retry_at > monotonic():
                self._refresh_at = 0.0
                raise HomeAssistantError("CalDAV rate limited")
            try:
                return await hass.async_add_executor_job(
                    self._get_events, start_date, end_date
                )
            except (*FETCH_ERRORS, HomeAssistantError) as err:
                # Retry the first failed range promptly, then at the fallback cadence.
                self._refresh_at = min(self._refresh_at, self._range_retry_at)
                self._range_retry_at = (
                    monotonic() + MIN_TIME_BETWEEN_UPDATES.total_seconds()
                )
                if isinstance(err, RateLimitError):
                    self._backoff(err)
                raise HomeAssistantError("CalDAV fetch error") from err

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

    def _get_changes(self) -> tuple[bool, str | None]:
        """Read the collection token before searching, without listing its history."""
        if self._sync_token:
            try:
                changes = cast(
                    SynchronizableCalendarObjectCollection,
                    self.calendar.get_objects_by_sync_token(
                        self._sync_token, disable_fallback=True
                    ),
                )
            except DAVError as err:
                if dav.ValidSyncToken.tag not in err.preconditions:
                    raise
            else:
                if not changes.truncated:
                    changed = changes.sync_token != self._sync_token or bool(changes)
                    return changed, changes.sync_token
        return True, cast(str | None, self.calendar.get_property(dav.SyncToken()))

    @override
    async def _async_update_data(self) -> CalendarEvent | None:
        """Get the latest data."""
        async with self._read_lock:
            if (remaining := self._retry_at - monotonic()) > 0:
                raise UpdateFailed("CalDAV rate limited", retry_after=remaining)
            try:
                return await self._async_poll()
            except RateLimitError as err:
                raise UpdateFailed(
                    "CalDAV rate limited", retry_after=self._backoff(err)
                ) from err
            except FETCH_ERRORS as err:
                raise UpdateFailed("Could not fetch CalDAV events") from err

    async def _async_poll(self) -> CalendarEvent | None:
        """Refresh the search window only when the collection or time requires it."""
        self.always_update = True
        token = None
        now = dt_util.now()
        window = (now.date(), now.utcoffset())
        if self._check_sync:
            try:
                changed, token = await self.hass.async_add_executor_job(
                    self._get_changes
                )
            except RateLimitError:
                raise
            except FETCH_ERRORS as err:
                changed = True
                if isinstance(err, DAVError) and (
                    err.status in (405, 501)
                    or dav.SupportedReport.tag in err.preconditions
                ):
                    self._check_sync = False
            else:
                self._check_sync = bool(token)
            if (
                not changed
                and monotonic() < self._refresh_at
                and self.last_update_success
                and self._window == window
                and (
                    self.data is None
                    or self.data.end_datetime_local.timestamp() > now.timestamp()
                )
            ):
                self.always_update = False
                return self.data
        start_of_today = dt_util.start_of_local_day(now.date())
        start_of_tomorrow = start_of_today + timedelta(days=self.days)

        # Bound stale results if the server misses changes or returns partial data.
        self._refresh_at = monotonic() + RECONCILE_INTERVAL.total_seconds()
        event, offset = await self.hass.async_add_executor_job(
            self._get_next_event, start_of_today, start_of_tomorrow
        )
        self.offset = offset
        self._window = window
        self._sync_token = token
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
            for start_dt in vevent.getrruleset() or []:
                _start_of_today: date | datetime
                _start_of_tomorrow: datetime | date
                if self.is_all_day(vevent):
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
                        dur = new_vevent.dtend.value - new_vevent.dtstart.value
                        new_vevent.dtend.value = start_dt + dur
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
            return dt_util.as_local(obj)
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
