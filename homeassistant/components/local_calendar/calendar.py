"""Calendar platform for a Local Calendar."""

import asyncio
from datetime import date, datetime, timedelta
import logging
from typing import Any, override

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import with_compat_options
from ical.event import Event, EventStatus
from ical.exceptions import CalendarParseError
from ical.store import EventStore, EventStoreError
from ical.timeline import Timeline, materialize_timeline
from ical.types import Range, Recur
import probatio

from homeassistant.components.calendar import (
    EVENT_END,
    EVENT_RRULE,
    EVENT_START,
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
    CalendarEventStatus,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import LocalCalendarConfigEntry
from .const import CONF_CALENDAR_NAME, DOMAIN, ICS_COMPAT_OPTIONS
from .store import LocalCalendarStore

_LOGGER = logging.getLogger(__name__)

PRODID = "-//homeassistant.io//local_calendar 1.0//EN"

# Materialize a bounded timeline of upcoming events on every update so the
# state can be recomputed synchronously, without walking recurrence rules in
# the event loop. Mirrors what remote_calendar does.
MAX_LOOKAHEAD_EVENTS = 20
MAX_LOOKAHEAD_TIME = timedelta(days=365)


def _parse_calendar(ics: str) -> Calendar:
    """Parse stored ICS content with legacy compatibility enabled."""
    with with_compat_options(ICS_COMPAT_OPTIONS):
        calendar = IcsCalendarStream.calendar_from_ics(ics)
        calendar.prodid = PRODID
        return calendar


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LocalCalendarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the local calendar platform."""
    store = config_entry.runtime_data
    ics = await store.async_load()
    calendar: Calendar = await hass.async_add_executor_job(_parse_calendar, ics)

    name = config_entry.data[CONF_CALENDAR_NAME]
    entity = LocalCalendarEntity(store, calendar, name, unique_id=config_entry.entry_id)
    async_add_entities([entity], True)


class LocalCalendarEntity(CalendarEntity):
    """A calendar entity backed by a local iCalendar file."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
    )

    def __init__(
        self,
        store: LocalCalendarStore,
        calendar: Calendar,
        name: str,
        unique_id: str,
    ) -> None:
        """Initialize LocalCalendarEntity."""
        self._store = store
        self._calendar = calendar
        self._calendar_lock = asyncio.Lock()
        self._timeline: Timeline | None = None
        self._attr_name = name
        self._attr_unique_id = unique_id

    @property
    @override
    def event(self) -> CalendarEvent | None:
        """Return the next upcoming event."""
        if self._timeline is None:
            return None
        events = (
            event
            for event in self._timeline.active_after(dt_util.now())
            if not _is_cancelled(event)
        )
        if event := next(events, None):
            return _get_calendar_event(event)
        return None

    @override
    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Get all events in a specific time frame."""

        def events_in_range() -> list[CalendarEvent]:
            events = self._calendar.timeline_tz(start_date.tzinfo).overlapping(
                start_date,
                end_date,
            )
            return [
                _get_calendar_event(event)
                for event in events
                if not _is_cancelled(event)
            ]

        return await self.hass.async_add_executor_job(events_in_range)

    async def async_update(self) -> None:
        """Update entity state with the next upcoming event."""

        def _get_timeline() -> Timeline:
            now = dt_util.now()
            return materialize_timeline(
                self._calendar.timeline_tz(now.tzinfo),
                start=now,
                stop=now + MAX_LOOKAHEAD_TIME,
                max_number_of_events=MAX_LOOKAHEAD_EVENTS,
            )

        self._timeline = await self.hass.async_add_executor_job(_get_timeline)

    async def _async_store(self) -> None:
        """Persist the calendar to disk."""
        content = IcsCalendarStream.calendar_to_ics(self._calendar)
        await self._store.async_store(content)

    @override
    async def async_create_event(self, **kwargs: Any) -> None:
        """Add a new event to calendar."""
        event = _parse_event(kwargs)
        async with self._calendar_lock:
            event_store = EventStore(self._calendar)
            await self.hass.async_add_executor_job(event_store.add, event)
            await self._async_store()
        await self.async_update_ha_state(force_refresh=True)

    @override
    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Delete an event on the calendar."""
        range_value: Range = Range.NONE
        if recurrence_range == Range.THIS_AND_FUTURE:
            range_value = Range.THIS_AND_FUTURE
        async with self._calendar_lock:
            try:
                EventStore(self._calendar).delete(
                    uid,
                    recurrence_id=recurrence_id,
                    recurrence_range=range_value,
                )
            except EventStoreError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="delete_event_error",
                ) from err
            await self._async_store()
        await self.async_update_ha_state(force_refresh=True)

    @override
    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Update an existing event on the calendar."""
        new_event = _parse_event(event)
        range_value: Range = Range.NONE
        if recurrence_range == Range.THIS_AND_FUTURE:
            range_value = Range.THIS_AND_FUTURE

        async with self._calendar_lock:
            event_store = EventStore(self._calendar)

            def apply_edit() -> None:
                event_store.edit(
                    uid,
                    new_event,
                    recurrence_id=recurrence_id,
                    recurrence_range=range_value,
                )

            try:
                await self.hass.async_add_executor_job(apply_edit)
            except EventStoreError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="update_event_error",
                ) from err
            await self._async_store()
        await self.async_update_ha_state(force_refresh=True)


def _parse_event(event: dict[str, Any]) -> Event:
    """Parse an ical event from a home assistant event dictionary."""
    if rrule := event.get(EVENT_RRULE):
        event[EVENT_RRULE] = Recur.from_rrule(rrule)

    # This function is called with new events created in the local timezone,
    # however ical library does not properly return recurrence_ids for
    # start dates with a timezone. For now, ensure any datetime is stored as a
    # floating local time to ensure we still apply proper local timezone rules.
    # This can be removed when ical is updated with a new recurrence_id format
    # https://github.com/home-assistant/core/issues/87759
    for key in (EVENT_START, EVENT_END):
        if (
            (value := event[key])
            and isinstance(value, datetime)
            and value.tzinfo is not None
        ):
            event[key] = dt_util.as_local(value).replace(tzinfo=None)
    # UNTIL in the rrule must be floating (timezone-naive) to match the
    # floating dtstart used by the ical library. Strip tzinfo from UNTIL
    # if present, converting to local time first.
    if (rrule_obj := event.get(EVENT_RRULE)) and isinstance(rrule_obj, Recur):
        if isinstance(rrule_obj.until, datetime) and rrule_obj.until.tzinfo is not None:
            rrule_obj.until = dt_util.as_local(rrule_obj.until).replace(tzinfo=None)

    try:
        return Event(**event)
    except CalendarParseError as err:
        _LOGGER.debug("Error parsing event input fields: %s (%s)", event, str(err))
        raise probatio.Invalid("Error parsing event input fields") from err


def _is_cancelled(event: Event) -> bool:
    """Return whether an event has been called off.

    rfc5545 keeps a cancelled event in the calendar rather than deleting it,
    and an imported calendar can carry one. A calendar entity does not return
    such events.
    """
    return event.status == EventStatus.CANCELLED


def _get_status(event: Event) -> CalendarEventStatus | None:
    """Return the status of an event, if a calendar entity reports that status.

    Cancelled events are filtered out before this, so they never reach here.
    ical's enum is a plain (str, Enum) rather than a StrEnum, so its value has to
    be read explicitly.
    """
    if event.status is None:
        return None
    try:
        return CalendarEventStatus(event.status.value.lower())
    except ValueError:
        return None


def _get_calendar_event(event: Event) -> CalendarEvent:
    """Return a CalendarEvent from an API event."""
    start: datetime | date
    end: datetime | date
    if isinstance(event.start, datetime) and isinstance(event.end, datetime):
        start = dt_util.as_local(event.start)
        end = dt_util.as_local(event.end)
        if (end - start) <= timedelta(seconds=0):
            end = start + timedelta(minutes=30)
    else:
        start = event.start
        end = event.end
        if (end - start) < timedelta(days=0):
            end = start + timedelta(days=1)

    return CalendarEvent(
        summary=event.summary or "",
        start=start,
        end=end,
        description=event.description,
        uid=event.uid,
        rrule=event.rrule.as_rrule_str() if event.rrule else None,
        recurrence_id=event.recurrence_id,
        location=event.location,
        status=_get_status(event),
    )
