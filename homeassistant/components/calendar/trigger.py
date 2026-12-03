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
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.automation import validate_top_level_schema_fields_in_options
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_state_change_event,
    async_track_time_interval,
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


type QueuedEventFetcher = Callable[[Timespan], Awaitable[list[QueuedCalendarEvent]]]


def get_entity(hass: HomeAssistant, entity_id: str) -> CalendarEntity:
    """Get the calendar entity for the provided entity_id."""
    component: EntityComponent[CalendarEntity] = hass.data[DATA_COMPONENT]
    if not (entity := component.get_entity(entity_id)) or not isinstance(
        entity, CalendarEntity
    ):
        raise HomeAssistantError(
            f"Entity does not exist {entity_id} or is not a calendar entity"
        )
    return entity


def queued_event_fetcher(
    hass: HomeAssistant, entity_id: str, event_type: str, offset: dt.timedelta
) -> QueuedEventFetcher:
    """Build a fetcher that produces a schedule of upcoming trigger events."""

    def get_trigger_time(event: CalendarEvent) -> dt.datetime:
        if event_type == EVENT_START:
            return event.start_datetime_local
        return event.end_datetime_local

    async def async_get_events(timespan: Timespan) -> list[QueuedCalendarEvent]:
        """Get calendar event triggers eligible to fire in the time span."""
        offset_timespan = timespan.with_offset(-1 * offset)
        entity = get_entity(hass, entity_id)
        active_events = await entity.async_get_events(
            hass,
            offset_timespan.start,
            _add_elapsed_time(offset_timespan.end, dt.timedelta(seconds=1)),
        )

        # Determine the trigger eligibility of events during this time span.
        # Example: For an EVENT_END trigger the event may start during this
        # time span, but need to be triggered later when the end happens.
        results = []
        for event in active_events:
            trigger_time = get_trigger_time(event)
            if trigger_time not in offset_timespan:
                continue
            results.append(
                QueuedCalendarEvent(_add_elapsed_time(trigger_time, offset), event)
            )

        _LOGGER.debug(
            "Scan events @ %s%s found %s eligible of %s active",
            offset_timespan,
            f" (offset={offset})" if offset else "",
            len(results),
            len(active_events),
        )
        results.sort(key=lambda x: x.trigger_time_utc)
        return results

    return async_get_events


class CalendarEventListener:
    """Helper class to listen to calendar events.

    This listener will poll every UPDATE_INTERVAL to fetch a set of upcoming
    calendar events in the upcoming window of time, putting them into a queue.
    The queue is drained by scheduling an alarm for the next upcoming event
    trigger time, one event at a time.
    """

    _timespan: Timespan

    def __init__(
        self,
        hass: HomeAssistant,
        entity_id: str,
        event_type: str,
        offset: dt.timedelta,
        action_runner: TriggerActionRunner,
    ) -> None:
        """Initialize CalendarEventListener."""
        self._hass = hass
        self._entity_id = entity_id
        self._action_runner = action_runner
        self._trigger_payload = {
            ATTR_ENTITY_ID: entity_id,
            "event": event_type,
            "offset": offset,
        }
        self._unsub_event: CALLBACK_TYPE | None = None
        self._unsub_refresh: CALLBACK_TYPE | None = None
        self._unsub_ready: CALLBACK_TYPE | None = None
        self._start_task: asyncio.Task[None] | None = None
        self._detached = False
        self._fetcher = queued_event_fetcher(hass, entity_id, event_type, offset)
        self._events: list[QueuedCalendarEvent] = []

    @staticmethod
    def _is_ready(state: State | None) -> bool:
        """Return whether the calendar has published an available state."""
        return state is not None and state.state in (STATE_ON, STATE_OFF)

    @callback
    def async_attach(self) -> asyncio.Task[None] | None:
        """Start listening now or when the calendar becomes available."""
        if self._is_ready(self._hass.states.get(self._entity_id)):
            self._start_task = self._hass.async_create_task(self._async_start())
            return self._start_task
        self._unsub_ready = async_track_state_change_event(
            self._hass, self._entity_id, self._handle_calendar_ready
        )
        return None

    @callback
    def _handle_calendar_ready(self, event: Event[EventStateChangedData]) -> None:
        """Start listening when the calendar first publishes an available state."""
        if self._unsub_ready is None or not self._is_ready(event.data["new_state"]):
            return
        self._unsub_ready()
        self._unsub_ready = None
        self._start_task = self._hass.async_create_task(self._async_start())

    async def _async_start(self) -> None:
        """Fetch upcoming events and set up periodic refresh."""
        self._timespan = Timespan.from_duration(dt_util.now(), UPDATE_INTERVAL)
        try:
            await self._async_fetch_events()
            if self._detached:
                return
            self._unsub_refresh = async_track_time_interval(
                self._hass, self._handle_refresh, UPDATE_INTERVAL
            )
            self._listen_next_calendar_event()
        finally:
            self._start_task = None

    async def _async_fetch_events(self) -> None:
        """Fetch events without stopping future refreshes on failure."""
        try:
            self._events.extend(await self._fetcher(self._timespan))
        except HomeAssistantError as ex:
            _LOGGER.error("Calendar trigger failed to fetch events: %s", ex)

    @callback
    def async_detach(self) -> None:
        """Detach the calendar event listener."""
        self._detached = True
        if self._unsub_ready:
            self._unsub_ready()
            self._unsub_ready = None
        if self._start_task:
            self._start_task.cancel()
            self._start_task = None
        self._clear_event_listener()
        if self._unsub_refresh:
            self._unsub_refresh()
        self._unsub_refresh = None

    @callback
    def _listen_next_calendar_event(self) -> None:
        """Set up the calendar event listener."""
        if self._detached or not self._events:
            return

        _LOGGER.debug(
            "Scheduled next event trigger for %s", self._events[0].trigger_time
        )
        self._unsub_event = async_track_point_in_time(
            self._hass,
            self._handle_calendar_event,
            self._events[0].trigger_time,
        )

    def _clear_event_listener(self) -> None:
        """Reset the event listener."""
        if self._unsub_event:
            self._unsub_event()
        self._unsub_event = None

    async def _handle_calendar_event(self, now: dt.datetime) -> None:
        """Handle calendar event."""
        if self._detached:
            return
        _LOGGER.debug("Calendar event @ %s", dt_util.as_local(now))
        self._dispatch_events(now)
        self._clear_event_listener()
        self._listen_next_calendar_event()

    def _dispatch_events(self, now: dt.datetime) -> None:
        """Dispatch all events that are eligible to fire."""
        now_utc = dt_util.as_utc(now)
        while self._events and self._events[0].trigger_time_utc <= now_utc:
            queued_event = self._events.pop(0)
            _LOGGER.debug("Dispatching event: %s", queued_event.event)
            payload = {
                **self._trigger_payload,
                "calendar_event": queued_event.event.as_dict(),
            }
            self._action_runner(payload, "calendar event state change")

    async def _handle_refresh(self, now_utc: dt.datetime) -> None:
        """Handle core config update."""
        if self._detached:
            return
        now = dt_util.as_local(now_utc)
        _LOGGER.debug("Refresh events @ %s", now)
        # Dispatch any eligible events in the boundary case where refresh
        # fires before the calendar event.
        self._dispatch_events(now)
        self._clear_event_listener()
        self._timespan = self._timespan.next_upcoming(now, UPDATE_INTERVAL)
        await self._async_fetch_events()
        self._listen_next_calendar_event()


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
        self._run_action = run_action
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
                self._run_action,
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
        listener = CalendarEventListener(
            self._hass, entity_id, event_type, offset, run_action
        )
        if task := listener.async_attach():
            await task
        return listener.async_detach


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
