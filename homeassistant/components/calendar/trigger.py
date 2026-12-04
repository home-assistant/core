"""Offer calendar automation rules."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import datetime as dt
import logging
from typing import TYPE_CHECKING, Any, Self, cast, override

import probatio

from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_ENTITY_ID,
    CONF_EVENT,
    CONF_OFFSET,
    CONF_OPTIONS,
    CONF_TARGET,
    EntityStateAttribute,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.automation import validate_top_level_schema_fields_in_options
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_state_change_event,
)
from homeassistant.helpers.target import TargetEntityChangeTracker, TargetSelection
from homeassistant.helpers.trigger import (
    Trigger,
    TriggerActionRunner,
    TriggerConfig,
    TriggerNotTriggeredReporter,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from . import CalendarEntity, CalendarEvent
from .const import DATA_COMPONENT, DOMAIN

_LOGGER = logging.getLogger(__name__)

EVENT_START = "start"
EVENT_END = "end"
UPDATE_INTERVAL = dt.timedelta(minutes=15)
RETRY_INTERVAL = dt.timedelta(minutes=1)

CONF_OFFSET_TYPE = "offset_type"
OFFSET_TYPE_BEFORE = "before"
OFFSET_TYPE_AFTER = "after"


_SINGLE_ENTITY_EVENT_OPTIONS_SCHEMA = {
    probatio.Required(CONF_ENTITY_ID): cv.entity_id,
    probatio.Optional(CONF_EVENT, default=EVENT_START): probatio.In(
        {EVENT_START, EVENT_END}
    ),
    probatio.Optional(CONF_OFFSET, default=dt.timedelta(0)): cv.time_period,
}

_SINGLE_ENTITY_EVENT_TRIGGER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_OPTIONS): _SINGLE_ENTITY_EVENT_OPTIONS_SCHEMA,
    },
)


def _apply_offset_type(options: dict[str, Any]) -> dict[str, Any]:
    if options.pop(CONF_OFFSET_TYPE, None) == OFFSET_TYPE_BEFORE:
        options[CONF_OFFSET] = -options[CONF_OFFSET]
    return options


_EVENT_TRIGGER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_OPTIONS, default={}): probatio.All(
            {
                probatio.Required(CONF_OFFSET, default=dt.timedelta(0)): cv.time_period,
                # Older configs set a positive offset with an offset type,
                # which is folded into the sign of the offset.
                probatio.Optional(CONF_OFFSET_TYPE): probatio.In(
                    {OFFSET_TYPE_BEFORE, OFFSET_TYPE_AFTER}
                ),
            },
            _apply_offset_type,
        ),
        probatio.Required(CONF_TARGET): cv.TARGET_FIELDS,
    }
)

# mypy: disallow-any-generics


def _add_elapsed_time(value: dt.datetime, delta: dt.timedelta) -> dt.datetime:
    """Add an elapsed timedelta via UTC.

    Adding a timedelta directly to a ZoneInfo datetime performs wall-clock
    arithmetic and resets fold=0 (PEP 495), which skips or repeats hours across
    DST transitions.
    """
    return dt_util.as_local(dt_util.as_utc(value) + delta)


@dataclass
class QueuedCalendarEvent:
    """An event that is queued to be fired in the future."""

    trigger_time: dt.datetime
    entity_id: str
    event: CalendarEvent

    @property
    def trigger_time_utc(self) -> dt.datetime:
        """Return the trigger time in UTC for fold-safe timeline comparisons."""
        return dt_util.as_utc(self.trigger_time)


@dataclass
class Timespan:
    """A half-open local time interval [start, end) for scanning active events.

    Bounds are kept in the local timezone so calendar entity queries anchor
    floating all-day (date) events to local midnight. Interval arithmetic and
    comparisons convert to UTC because same-timezone ZoneInfo comparisons and
    timedelta math ignore fold across DST transitions (PEP 495).
    """

    start: dt.datetime
    """The start datetime of the interval in local time."""

    end: dt.datetime
    """The end datetime (exclusive) of the interval in local time."""

    @classmethod
    def from_duration(cls, start: dt.datetime, duration: dt.timedelta) -> Self:
        """Create a time span of the specified elapsed duration."""
        return cls(start, _add_elapsed_time(start, duration))

    def with_offset(self, offset: dt.timedelta) -> Timespan:
        """Return a new interval shifted by the specified elapsed offset."""
        return Timespan(
            _add_elapsed_time(self.start, offset),
            _add_elapsed_time(self.end, offset),
        )

    def __contains__(self, trigger: dt.datetime) -> bool:
        """Return true if the trigger instant falls within the time span."""
        return (
            dt_util.as_utc(self.start)
            <= dt_util.as_utc(trigger)
            < dt_util.as_utc(self.end)
        )

    def next_upcoming(self, now: dt.datetime, interval: dt.timedelta) -> Timespan:
        """Return an adjacent, non-overlapping time span following this one."""
        # Refresh timers drift slightly past self.end (e.g. fetch latency or
        # event loop delay); use max() to catch up rather than falling behind.
        next_end_utc = max(dt_util.as_utc(self.end), dt_util.as_utc(now)) + interval
        return Timespan(self.end, dt_util.as_local(next_end_utc))

    @override
    def __str__(self) -> str:
        """Return a string representing the half open interval time span."""
        return f"[{self.start}, {self.end})"


type QueuedEventFetcher = Callable[
    [Timespan], Awaitable[list[QueuedCalendarEvent] | None]
]


def get_entity(hass: HomeAssistant, entity_id: str) -> CalendarEntity | None:
    """Get the live calendar entity after it publishes its first state."""
    component: EntityComponent[CalendarEntity] | None = hass.data.get(DATA_COMPONENT)
    entity = component.get_entity(entity_id) if component else None
    if not isinstance(entity, CalendarEntity):
        return None
    state = hass.states.get(entity_id)
    if state is None or state.attributes.get(EntityStateAttribute.RESTORED):
        return None
    return entity


def queued_event_fetcher(
    hass: HomeAssistant, entity_id: str, event_type: str, offset: dt.timedelta
) -> QueuedEventFetcher:
    """Build a fetcher that produces a schedule of upcoming trigger events."""
    fetch_failed = False

    def failure_log_level() -> int:
        """Use error level for the first failure in an outage."""
        nonlocal fetch_failed
        level = logging.DEBUG if fetch_failed else logging.ERROR
        fetch_failed = True
        return level

    def get_trigger_time(event: CalendarEvent) -> dt.datetime:
        if event_type == EVENT_START:
            return event.start_datetime_local
        return event.end_datetime_local

    async def async_get_events(timespan: Timespan) -> list[QueuedCalendarEvent] | None:
        """Get calendar event triggers eligible to fire in the time span."""
        nonlocal fetch_failed
        offset_timespan = timespan.with_offset(-1 * offset)
        if (entity := get_entity(hass, entity_id)) is None:
            _LOGGER.log(
                failure_log_level(),
                "Entity does not exist %s or is not a calendar entity",
                entity_id,
            )
            return None
        try:
            active_events = await entity.async_get_events(
                hass,
                offset_timespan.start,
                _add_elapsed_time(offset_timespan.end, dt.timedelta(seconds=1)),
            )
        except HomeAssistantError as err:
            _LOGGER.log(
                failure_log_level(),
                "Calendar trigger failed to fetch events for %s: %s",
                entity_id,
                err,
            )
            return None
        except Exception:
            _LOGGER.log(
                failure_log_level(),
                "Calendar trigger failed to fetch events for %s",
                entity_id,
                exc_info=True,
            )
            return None
        fetch_failed = False

        # Determine the trigger eligibility of events during this time span.
        # Example: For an EVENT_END trigger the event may start during this
        # time span, but need to be triggered later when the end happens.
        results = []
        for event in active_events:
            trigger_time = get_trigger_time(event)
            if trigger_time not in offset_timespan:
                continue
            results.append(
                QueuedCalendarEvent(
                    _add_elapsed_time(trigger_time, offset), entity_id, event
                )
            )

        _LOGGER.debug(
            "Scan events @ %s%s found %s eligible of %s active",
            offset_timespan,
            f" (offset={offset})" if offset else "",
            len(results),
            len(active_events),
        )
        return results

    return async_get_events


class CalendarEventQueue:
    """Dispatch queued events from all calendars for one trigger."""

    def __init__(
        self,
        hass: HomeAssistant,
        event_type: str,
        offset: dt.timedelta,
        action_runner: TriggerActionRunner,
    ) -> None:
        """Initialize an empty queue."""
        self._hass = hass
        self._event_type = event_type
        self._offset = offset
        self._action_runner = action_runner
        self._unsub_event: CALLBACK_TYPE | None = None
        self._events: list[QueuedCalendarEvent] = []

    @callback
    def async_add_events(self, events: list[QueuedCalendarEvent]) -> None:
        """Add events to the shared schedule."""
        if not events:
            return
        self._events.extend(events)
        self._events.sort(key=lambda event: event.trigger_time_utc)
        self._schedule_next_event()

    @callback
    def async_clear(self) -> None:
        """Remove all queued events and cancel the alarm."""
        self._events.clear()
        self._clear_event_listener()

    def _schedule_next_event(self) -> None:
        """Schedule an alarm for the first event in the queue."""
        self._clear_event_listener()
        if not self._events:
            return
        self._unsub_event = async_track_point_in_time(
            self._hass, self._handle_calendar_event, self._events[0].trigger_time
        )

    def _clear_event_listener(self) -> None:
        """Cancel any pending alarm."""
        if self._unsub_event:
            self._unsub_event()
            self._unsub_event = None

    @callback
    def _handle_calendar_event(self, _: dt.datetime) -> None:
        """Dispatch events when the alarm fires."""
        self._unsub_event = None
        now = dt_util.utcnow()
        while self._events and self._events[0].trigger_time_utc <= now:
            queued_event = self._events.pop(0)
            _LOGGER.debug("Dispatching event: %s", queued_event.event)
            payload = {
                ATTR_ENTITY_ID: queued_event.entity_id,
                "event": self._event_type,
                "offset": self._offset,
                "calendar_event": queued_event.event.as_dict(),
            }
            try:
                self._action_runner(payload, "calendar event state change")
            except TemplateError as err:
                _LOGGER.error(
                    "Error rendering calendar trigger variables for %s: %s",
                    queued_event.entity_id,
                    err,
                )
        self._schedule_next_event()


class CalendarEventListener:
    """Fetch events from one calendar for a shared trigger queue."""

    _timespan: Timespan

    def __init__(
        self,
        hass: HomeAssistant,
        entity_id: str,
        event_type: str,
        offset: dt.timedelta,
        queue: CalendarEventQueue,
    ) -> None:
        """Initialize CalendarEventListener."""
        self._hass = hass
        self._entity_id = entity_id
        self._queue = queue
        self._unsub_refresh: CALLBACK_TYPE | None = None
        self._unsub_ready: CALLBACK_TYPE | None = None
        self._fetch_task: asyncio.Task[None] | None = None
        self._detached = False
        self._fetcher = queued_event_fetcher(hass, entity_id, event_type, offset)
        self._retry_fetch = False

    @callback
    def async_attach(self) -> None:
        """Start listening now or when the calendar entity loads."""
        if get_entity(self._hass, self._entity_id) is not None:
            self._fetch_task = self._hass.async_create_task(self._async_start())
            return
        self._unsub_ready = async_track_state_change_event(
            self._hass, self._entity_id, self._handle_calendar_ready
        )

    @callback
    def _handle_calendar_ready(self, event: Event[EventStateChangedData]) -> None:
        """Start when the live entity publishes its first state."""
        if (
            self._unsub_ready is None
            or event.data["new_state"] is None
            or get_entity(self._hass, self._entity_id) is None
        ):
            return
        self._unsub_ready()
        self._unsub_ready = None
        self._fetch_task = self._hass.async_create_task(self._async_start())

    async def _async_start(self) -> None:
        """Fetch upcoming events and set up periodic refresh."""
        self._timespan = Timespan.from_duration(dt_util.now(), UPDATE_INTERVAL)
        await self._async_fetch_and_schedule()

    async def _async_fetch_and_schedule(self) -> None:
        """Fetch events and schedule the next scan or retry."""
        try:
            events = await self._fetcher(self._timespan)
            if self._detached:
                return
            self._retry_fetch = events is None
            if events is None:
                next_refresh = _add_elapsed_time(dt_util.now(), RETRY_INTERVAL)
            else:
                self._queue.async_add_events(events)
                next_refresh = self._timespan.end
            self._unsub_refresh = async_track_point_in_time(
                self._hass, self._handle_refresh, next_refresh
            )
        finally:
            self._fetch_task = None

    @callback
    def async_detach(self) -> None:
        """Detach the calendar event listener."""
        self._detached = True
        if self._unsub_ready:
            self._unsub_ready()
            self._unsub_ready = None
        if self._fetch_task:
            self._fetch_task.cancel()
            self._fetch_task = None
        if self._unsub_refresh:
            self._unsub_refresh()
        self._unsub_refresh = None

    @callback
    def _handle_refresh(self, _: dt.datetime) -> None:
        """Start the next scan without blocking other calendar entities."""
        self._unsub_refresh = None
        now = dt_util.now()
        _LOGGER.debug("Refresh events @ %s", now)
        if self._retry_fetch:
            start = max(now, self._timespan.start, key=dt_util.as_utc)
            self._timespan = Timespan.from_duration(start, UPDATE_INTERVAL)
        else:
            self._timespan = self._timespan.next_upcoming(now, UPDATE_INTERVAL)
        self._fetch_task = self._hass.async_create_background_task(
            self._async_fetch_and_schedule(),
            f"Refresh calendar trigger for {self._entity_id}",
        )


class TargetCalendarEventListener(TargetEntityChangeTracker):
    """Helper class to listen to calendar events for target entity changes."""

    def __init__(
        self,
        hass: HomeAssistant,
        target_selection: TargetSelection,
        event_type: str,
        offset: dt.timedelta,
        run_action: TriggerActionRunner,
    ) -> None:
        """Initialize the state change tracker."""

        def entity_filter(entities: set[str]) -> set[str]:
            return {
                entity_id
                for entity_id in entities
                if split_entity_id(entity_id)[0] == DOMAIN
            }

        super().__init__(hass, target_selection, entity_filter)
        self._event_type = event_type
        self._offset = offset
        self._queue = CalendarEventQueue(hass, event_type, offset, run_action)
        self._listeners: list[CalendarEventListener] = []

    @callback
    @override
    def _handle_entities_update(self, tracked_entities: set[str]) -> None:
        """Restart listeners because target IDs can refer to different entities."""
        self._detach_listeners()
        for entity_id in tracked_entities:
            listener = CalendarEventListener(
                self._hass,
                entity_id,
                self._event_type,
                self._offset,
                self._queue,
            )
            self._listeners.append(listener)
            listener.async_attach()

    @override
    def _unsubscribe(self) -> None:
        """Unsubscribe from all events."""
        super()._unsubscribe()
        self._detach_listeners()

    def _detach_listeners(self) -> None:
        """Detach all calendar event listeners."""
        for listener in self._listeners:
            listener.async_detach()
        self._listeners.clear()
        self._queue.async_clear()


class SingleEntityEventTrigger(Trigger):
    """Legacy single calendar entity event trigger."""

    _options: dict[str, Any]

    @classmethod
    @override
    async def async_validate_complete_config(
        cls, hass: HomeAssistant, complete_config: ConfigType
    ) -> ConfigType:
        """Validate complete config."""
        with validate_top_level_schema_fields_in_options(
            complete_config, _SINGLE_ENTITY_EVENT_OPTIONS_SCHEMA
        ) as config:
            return await super().async_validate_complete_config(hass, config)

    @classmethod
    @override
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        return cast(ConfigType, _SINGLE_ENTITY_EVENT_TRIGGER_SCHEMA(config))

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Initialize trigger."""
        super().__init__(hass, config)

        if TYPE_CHECKING:
            assert config.options is not None
        self._options = config.options

    @override
    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Attach a trigger."""

        entity_id = self._options[CONF_ENTITY_ID]
        event_type = self._options[CONF_EVENT]
        offset = self._options[CONF_OFFSET]

        if split_entity_id(entity_id)[0] != DOMAIN:
            raise HomeAssistantError(f"{entity_id} is not a calendar entity")
        queue = CalendarEventQueue(self._hass, event_type, offset, run_action)
        listener = CalendarEventListener(
            self._hass, entity_id, event_type, offset, queue
        )

        @callback
        def detach() -> None:
            listener.async_detach()
            queue.async_clear()

        listener.async_attach()
        return detach


class EventTrigger(Trigger):
    """Calendar event trigger."""

    _options: dict[str, Any]
    _event_type: str

    @classmethod
    @override
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        return cast(ConfigType, _EVENT_TRIGGER_SCHEMA(config))

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Initialize trigger."""
        super().__init__(hass, config)

        if TYPE_CHECKING:
            assert config.target is not None
            assert config.options is not None
        self._target = config.target
        self._options = config.options

    @override
    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Attach a trigger."""

        offset = self._options[CONF_OFFSET]
        target_selection = TargetSelection(self._target)
        if not target_selection.has_any_target:
            raise HomeAssistantError(f"No target defined in {self._target}")
        listener = TargetCalendarEventListener(
            self._hass, target_selection, self._event_type, offset, run_action
        )
        return await listener.async_setup()


class EventStartedTrigger(EventTrigger):
    """Calendar event started trigger."""

    _event_type = EVENT_START


class EventEndedTrigger(EventTrigger):
    """Calendar event ended trigger."""

    _event_type = EVENT_END


TRIGGERS: dict[str, type[Trigger]] = {
    "_": SingleEntityEventTrigger,
    "event_started": EventStartedTrigger,
    "event_ended": EventEndedTrigger,
}


async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
    """Return the triggers for calendars."""
    return TRIGGERS
