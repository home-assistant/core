"""Allows the creation of a sensor that filters state property."""

from collections import Counter, deque
from copy import copy
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
import math
from numbers import Number
import statistics
from typing import TYPE_CHECKING, Any, cast, override

import probatio

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.input_number import DOMAIN as INPUT_NUMBER_DOMAIN
from homeassistant.components.recorder import get_instance, history
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityCapabilityAttribute,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_NAME,
    CONF_UNIQUE_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device import async_entity_id_to_device
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.reload import async_setup_reload_service
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType, StateType
from homeassistant.util import dt as dt_util
from homeassistant.util.decorator import Registry

from .const import (
    CONF_FILTER_LOWER_BOUND,
    CONF_FILTER_NAME,
    CONF_FILTER_PRECISION,
    CONF_FILTER_RADIUS,
    CONF_FILTER_TIME_CONSTANT,
    CONF_FILTER_UPPER_BOUND,
    CONF_FILTER_WINDOW_SIZE,
    CONF_FILTERS,
    CONF_MAX_SUB_INTERVAL,
    CONF_TIME_SMA_TYPE,
    DEFAULT_FILTER_RADIUS,
    DEFAULT_FILTER_TIME_CONSTANT,
    DEFAULT_PRECISION,
    DEFAULT_WINDOW_SIZE,
    DOMAIN,
    FILTER_NAME_LOWPASS,
    FILTER_NAME_OUTLIER,
    FILTER_NAME_RANGE,
    FILTER_NAME_THROTTLE,
    FILTER_NAME_TIME_SMA,
    FILTER_NAME_TIME_THROTTLE,
    PLATFORMS,
    TIME_SMA_LAST,
    WINDOW_SIZE_UNIT_NUMBER_EVENTS,
    WINDOW_SIZE_UNIT_TIME,
    FilterEntityStateAttribute,
)

_LOGGER = logging.getLogger(__name__)

FILTERS: Registry[str, type[Filter]] = Registry()

ICON = "mdi:chart-line-variant"

FILTER_SCHEMA = probatio.Schema(
    {probatio.Optional(CONF_FILTER_PRECISION): probatio.Coerce(int)}
)

# A zero max_sub_interval turns the option off, as in the derivative integration
MAX_SUB_INTERVAL_SCHEMA = probatio.All(
    cv.time_period, cv.positive_timedelta, lambda value: value or None
)

FILTER_OUTLIER_SCHEMA = FILTER_SCHEMA.extend(
    {
        probatio.Required(CONF_FILTER_NAME): FILTER_NAME_OUTLIER,
        probatio.Optional(
            CONF_FILTER_WINDOW_SIZE, default=DEFAULT_WINDOW_SIZE
        ): probatio.Coerce(int),
        probatio.Optional(
            CONF_FILTER_RADIUS, default=DEFAULT_FILTER_RADIUS
        ): probatio.Coerce(float),
    }
)

FILTER_LOWPASS_SCHEMA = FILTER_SCHEMA.extend(
    {
        probatio.Required(CONF_FILTER_NAME): FILTER_NAME_LOWPASS,
        probatio.Optional(
            CONF_FILTER_WINDOW_SIZE, default=DEFAULT_WINDOW_SIZE
        ): probatio.Coerce(int),
        probatio.Optional(
            CONF_FILTER_TIME_CONSTANT, default=DEFAULT_FILTER_TIME_CONSTANT
        ): probatio.Coerce(int),
        probatio.Optional(CONF_MAX_SUB_INTERVAL): MAX_SUB_INTERVAL_SCHEMA,
    }
)

FILTER_RANGE_SCHEMA = FILTER_SCHEMA.extend(
    {
        probatio.Required(CONF_FILTER_NAME): FILTER_NAME_RANGE,
        probatio.Optional(CONF_FILTER_LOWER_BOUND): probatio.Coerce(float),
        probatio.Optional(CONF_FILTER_UPPER_BOUND): probatio.Coerce(float),
    }
)

FILTER_TIME_SMA_SCHEMA = FILTER_SCHEMA.extend(
    {
        probatio.Required(CONF_FILTER_NAME): FILTER_NAME_TIME_SMA,
        probatio.Optional(CONF_TIME_SMA_TYPE, default=TIME_SMA_LAST): probatio.In(
            [TIME_SMA_LAST]
        ),
        probatio.Required(CONF_FILTER_WINDOW_SIZE): probatio.All(
            cv.time_period, cv.positive_timedelta
        ),
        probatio.Optional(CONF_MAX_SUB_INTERVAL): MAX_SUB_INTERVAL_SCHEMA,
    }
)

FILTER_THROTTLE_SCHEMA = FILTER_SCHEMA.extend(
    {
        probatio.Required(CONF_FILTER_NAME): FILTER_NAME_THROTTLE,
        probatio.Optional(
            CONF_FILTER_WINDOW_SIZE, default=DEFAULT_WINDOW_SIZE
        ): probatio.Coerce(int),
    }
)

FILTER_TIME_THROTTLE_SCHEMA = FILTER_SCHEMA.extend(
    {
        probatio.Required(CONF_FILTER_NAME): FILTER_NAME_TIME_THROTTLE,
        probatio.Required(CONF_FILTER_WINDOW_SIZE): probatio.All(
            cv.time_period, cv.positive_timedelta
        ),
        probatio.Optional(CONF_MAX_SUB_INTERVAL): MAX_SUB_INTERVAL_SCHEMA,
    }
)

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_ENTITY_ID): probatio.Any(
            cv.entity_domain(SENSOR_DOMAIN),
            cv.entity_domain(BINARY_SENSOR_DOMAIN),
            cv.entity_domain(INPUT_NUMBER_DOMAIN),
        ),
        probatio.Optional(CONF_NAME): cv.string,
        probatio.Optional(CONF_UNIQUE_ID): cv.string,
        probatio.Required(CONF_FILTERS): probatio.All(
            probatio.EnsureList(),
            [
                probatio.TaggedUnion(
                    CONF_FILTER_NAME,
                    [
                        FILTER_OUTLIER_SCHEMA,
                        FILTER_LOWPASS_SCHEMA,
                        FILTER_TIME_SMA_SCHEMA,
                        FILTER_THROTTLE_SCHEMA,
                        FILTER_TIME_THROTTLE_SCHEMA,
                        FILTER_RANGE_SCHEMA,
                    ],
                )
            ],
        ),
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the template sensors."""

    await async_setup_reload_service(hass, DOMAIN, PLATFORMS)

    name: str | None = config.get(CONF_NAME)
    unique_id: str | None = config.get(CONF_UNIQUE_ID)
    entity_id: str = config[CONF_ENTITY_ID]

    filter_configs: list[dict[str, Any]] = config[CONF_FILTERS]
    filters = [
        FILTERS[_filter.pop(CONF_FILTER_NAME)](entity=entity_id, **_filter)
        for _filter in filter_configs
    ]

    async_add_entities([SensorFilter(name, unique_id, entity_id, filters)])


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Filter sensor entry."""
    name: str = entry.options[CONF_NAME]
    entity_id: str = entry.options[CONF_ENTITY_ID]

    filter_config = {
        k: v for k, v in entry.options.items() if k not in (CONF_NAME, CONF_ENTITY_ID)
    }
    if CONF_FILTER_WINDOW_SIZE in filter_config and isinstance(
        filter_config[CONF_FILTER_WINDOW_SIZE], dict
    ):
        filter_config[CONF_FILTER_WINDOW_SIZE] = timedelta(
            **filter_config[CONF_FILTER_WINDOW_SIZE]
        )
    if CONF_MAX_SUB_INTERVAL in filter_config:
        filter_config[CONF_MAX_SUB_INTERVAL] = (
            timedelta(**filter_config[CONF_MAX_SUB_INTERVAL]) or None
        )

    filters = [
        FILTERS[filter_config.pop(CONF_FILTER_NAME)](entity=entity_id, **filter_config)
    ]

    async_add_entities(
        [
            SensorFilter(
                name,
                entry.entry_id,
                entity_id,
                filters,
                device=async_entity_id_to_device(hass, entity_id),
            )
        ]
    )


class SensorFilter(SensorEntity):
    """Representation of a Filter Sensor."""

    _attr_should_poll = False

    def __init__(
        self,
        name: str | None,
        unique_id: str | None,
        entity_id: str,
        filters: list[Filter],
        device: AnyDeviceEntry | None = None,
    ) -> None:
        """Initialize the sensor."""
        self._attr_name = name
        self._attr_unique_id = unique_id
        self.device_entry = device
        self._entity = entity_id
        self._attr_native_unit_of_measurement = None
        self._state: StateType = None
        self._filters = filters
        self._attr_icon = None
        self._attr_device_class = None
        self._attr_state_class = None
        self._attr_extra_state_attributes = {
            FilterEntityStateAttribute.ENTITY_ID: entity_id
        }
        # All are keyed by the position of the filter in the chain
        self._refresh_inputs: dict[int, tuple[_State, State]] = {}
        self._refresh_timers: dict[int, CALLBACK_TYPE] = {}
        self._refresh_due: dict[int, float] = {}

    @callback
    def _update_filter_sensor_state_event(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Handle device state changes."""
        _LOGGER.debug("Update filter on event: %s", event)
        self._update_filter_sensor_state(event.data["new_state"])

    @callback
    def _update_filter_sensor_state(
        self, new_state: State | None, update_ha: bool = True
    ) -> None:
        """Process device state changes."""
        if new_state is None or new_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            self._async_stop_refresh()

        if new_state is None:
            _LOGGER.warning(
                "While updating filter %s, the new_state is None", self.name
            )
            self._state = None
            self.async_write_ha_state()
            return

        if new_state.state == STATE_UNKNOWN:
            self._state = None
            self.async_write_ha_state()
            return

        if new_state.state == STATE_UNAVAILABLE:
            self._attr_available = False
            self.async_write_ha_state()
            return

        self._attr_available = True

        temp_state = _State(new_state.last_updated, new_state.state)

        # A filter that skips the value, like a throttle, would otherwise leave
        # the numeric filters after it refreshing while the source is invalid
        if not isinstance(FilterState(temp_state).state, Number):
            for index, filt in enumerate(self._filters):
                if filt.only_numbers:
                    self._async_cancel_refresh(index)

        # Reset before filtering so the new unit's first reading is kept
        if self._attr_native_unit_of_measurement != new_state.attributes.get(
            EntityStateAttribute.UNIT_OF_MEASUREMENT
        ):
            self._async_stop_refresh()
            for filt in self._filters:
                filt.reset()
            self._attr_native_unit_of_measurement = new_state.attributes.get(
                EntityStateAttribute.UNIT_OF_MEASUREMENT
            )

        if not self._async_run_filters(
            temp_state, new_state, schedule_refresh=update_ha
        ):
            return

        self._async_set_source_attributes(new_state)

        if update_ha:
            self.async_write_ha_state()

    @callback
    def _async_set_source_attributes(self, source: State) -> None:
        """Copy the attributes of the source reading the new value came from."""
        self._attr_icon = source.attributes.get(EntityStateAttribute.ICON, ICON)
        self._attr_device_class = source.attributes.get(
            EntityStateAttribute.DEVICE_CLASS
        )
        self._attr_state_class = source.attributes.get(
            SensorEntityCapabilityAttribute.STATE_CLASS
        )

    @callback
    def _async_run_filters(
        self,
        temp_state: _State,
        source: State,
        start: int = 0,
        *,
        schedule_refresh: bool = True,
    ) -> bool:
        """Run the filters from position start and return if there is a new value."""
        source_value = temp_state.state
        try:
            for index, filt in enumerate(self._filters[start:], start):
                filtered_state = filt.filter_state(copy(temp_state))
                _LOGGER.debug(
                    "%s(%s=%s) -> %s",
                    filt.name,
                    self._entity,
                    temp_state.state,
                    "skip" if filt.skip_processing else filtered_state.state,
                )
                if filt.max_sub_interval is not None:
                    if filt.refresh_needed:
                        self._refresh_inputs[index] = (temp_state, source)
                        if schedule_refresh:
                            self._async_schedule_refresh(index)
                    else:
                        self._async_cancel_refresh(index)
                if filt.skip_processing:
                    return False
                temp_state = filtered_state
        except ValueError:
            self._async_stop_refresh()
            _LOGGER.error(
                "Could not convert state: %s (%s) to number",
                source_value,
                type(source_value),
            )
            return False

        self._state = temp_state.state
        return True

    @callback
    def _async_schedule_refresh(self, index: int) -> None:
        """Start, or restart, the refresh timer of the filter at position index."""
        max_sub_interval = self._filters[index].max_sub_interval
        if TYPE_CHECKING:
            assert max_sub_interval is not None
        if cancel := self._refresh_timers.pop(index, None):
            cancel()
        self._refresh_due[index] = (
            self.hass.loop.time() + max_sub_interval.total_seconds()
        )
        self._refresh_timers[index] = async_call_later(
            self.hass, max_sub_interval, partial(self._async_refresh, index)
        )

    @callback
    def _async_refresh(self, index: int, now: datetime) -> None:
        """Repeat the last input of the filters that are due, in chain order."""
        due = self._refresh_due[index]
        updated = False
        # Timers due together fire in any order, but an earlier filter's refresh
        # already re-arms the later ones, so they must not also refresh on their own
        for position in sorted(
            position for position, when in self._refresh_due.items() if when <= due
        ):
            # Re-armed by an earlier refresh in this loop, or stopped
            if self._refresh_due.get(position, math.inf) > due:
                continue
            _LOGGER.debug(
                "%s: Refreshing filter %s as max_sub_interval has passed",
                self.entity_id,
                self._filters[position].name,
            )
            temp_state, source = self._refresh_inputs[position]
            # Filters before this one got no new input, so they must not run again
            if self._async_run_filters(_State(now, temp_state.state), source, position):
                self._async_set_source_attributes(source)
                updated = True
        if updated:
            self.async_write_ha_state()

    @callback
    def _async_cancel_refresh(self, index: int) -> None:
        """Cancel the refresh timer of the filter at position index."""
        if cancel := self._refresh_timers.pop(index, None):
            cancel()
        self._refresh_inputs.pop(index, None)
        self._refresh_due.pop(index, None)

    @callback
    def _async_stop_refresh(self) -> None:
        """Cancel all refresh timers and forget the inputs they would repeat."""
        for cancel in self._refresh_timers.values():
            cancel()
        self._refresh_timers.clear()
        self._refresh_inputs.clear()
        self._refresh_due.clear()

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        last_replayed: datetime | None = None
        self.async_on_remove(self._async_stop_refresh)

        if "recorder" in self.hass.config.components:
            history_list = []
            largest_window_items = 0
            largest_window_time = timedelta(0)

            # Determine the largest window_size by type
            for filt in self._filters:
                if (
                    filt.window_unit == WINDOW_SIZE_UNIT_NUMBER_EVENTS
                    and largest_window_items < (size := cast(int, filt.window_size))
                ):
                    largest_window_items = size
                elif (
                    filt.window_unit == WINDOW_SIZE_UNIT_TIME
                    and largest_window_time < (val := cast(timedelta, filt.window_size))
                ):
                    largest_window_time = val

            # Retrieve the largest window_size of each type
            if largest_window_items > 0:
                filter_history = await get_instance(self.hass).async_add_executor_job(
                    partial(
                        history.get_last_state_changes,
                        self.hass,
                        largest_window_items,
                        entity_id=self._entity,
                    )
                )
                if self._entity in filter_history:
                    history_list.extend(filter_history[self._entity])
            if largest_window_time > timedelta(seconds=0):
                start = dt_util.utcnow() - largest_window_time
                filter_history = await get_instance(self.hass).async_add_executor_job(
                    partial(
                        history.state_changes_during_period,
                        self.hass,
                        start,
                        entity_id=self._entity,
                    )
                )
                if self._entity in filter_history:
                    history_list.extend(
                        [
                            state
                            for state in filter_history[self._entity]
                            if state not in history_list
                        ]
                    )

            # Sort the window states
            history_list = sorted(history_list, key=lambda s: s.last_updated)
            _LOGGER.debug(
                "Loading from history: %s",
                [(s.state, s.last_updated) for s in history_list],
            )

            # Replay history through the filter chain
            for state in history_list:
                if state.state not in [STATE_UNKNOWN, STATE_UNAVAILABLE, None]:
                    self._update_filter_sensor_state(state, False)
                else:
                    # As when it happens live, inputs from before it are not repeated
                    self._async_stop_refresh()
            if history_list:
                last_replayed = history_list[-1].last_updated

        @callback
        def _async_hass_started(hass: HomeAssistant) -> None:
            """Delay source entity tracking."""
            # A source that stays steady sends no event to start the timers
            if (
                source_state := hass.states.get(self._entity)
            ) is not None and source_state.state not in (
                STATE_UNKNOWN,
                STATE_UNAVAILABLE,
            ):
                for index in self._refresh_inputs:
                    self._async_schedule_refresh(index)

            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._entity], self._update_filter_sensor_state_event
                )
            )
            # Changes made while starting were not tracked
            if (
                (state := hass.states.get(self._entity)) is not None
                and state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
                and (last_replayed is None or state.last_updated > last_replayed)
            ):
                self._update_filter_sensor_state(state)

        self.async_on_remove(async_at_started(self.hass, _async_hass_started))

    @property
    @override
    def native_value(self) -> datetime | StateType:
        """Return the state of the sensor."""
        if self._state is not None and self.device_class == SensorDeviceClass.TIMESTAMP:
            return datetime.fromisoformat(str(self._state))

        return self._state


class FilterState:
    """State abstraction for filter usage."""

    state: str | float | int

    def __init__(self, state: _State) -> None:
        """Initialize with HA State object."""
        self.timestamp = state.last_updated
        try:
            self.state = float(state.state)
        except ValueError:
            self.state = state.state

    def set_precision(self, precision: int | None) -> None:
        """Set precision of Number based states."""
        if precision is not None and isinstance(self.state, Number):
            value = round(float(self.state), precision)
            self.state = int(value) if precision == 0 else value

    @override
    def __str__(self) -> str:
        """Return state as the string representation of FilterState."""
        return str(self.state)

    @override
    def __repr__(self) -> str:
        """Return timestamp and state as the representation of FilterState."""
        return f"{self.timestamp} : {self.state}"


@dataclass
class _State:
    """Simplified State class.

    The standard State class only accepts string in `state`,
    and we are only interested in two properties.
    """

    last_updated: datetime
    state: str | float | int


class Filter:
    """Filter skeleton."""

    def __init__(
        self,
        name: str,
        window_size: int | timedelta,
        entity: str,
        precision: int | None,
        max_sub_interval: timedelta | None = None,
    ) -> None:
        """Initialize common attributes.

        :param window_size: size of the sliding window that holds previous values
        :param precision: round filtered value to precision value
        :param entity: used for debugging only
        """
        if isinstance(window_size, int):
            self.states: deque[FilterState] = deque(maxlen=window_size)
            self.window_unit = WINDOW_SIZE_UNIT_NUMBER_EVENTS
        else:
            self.states = deque(maxlen=0)
            self.window_unit = WINDOW_SIZE_UNIT_TIME
        self.filter_precision = precision
        self._name = name
        self._entity = entity
        self._skip_processing = False
        self._window_size = window_size
        self._store_raw = False
        self._only_numbers = True
        self._max_sub_interval = max_sub_interval

    @property
    def window_size(self) -> int | timedelta:
        """Return window size."""
        return self._window_size

    @property
    def max_sub_interval(self) -> timedelta | None:
        """Return how long the input may be quiet before the filter is refreshed."""
        return self._max_sub_interval

    @property
    def refresh_needed(self) -> bool:
        """Return whether repeating the last input can change the output."""
        return True

    @property
    def only_numbers(self) -> bool:
        """Return whether the filter accepts only numbers."""
        return self._only_numbers

    @property
    def name(self) -> str:
        """Return filter name."""
        return self._name

    @property
    def skip_processing(self) -> bool:
        """Return whether the current filter_state should be skipped."""
        return self._skip_processing

    def reset(self) -> None:
        """Reset filter."""
        self.states.clear()

    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement filter."""
        raise NotImplementedError

    def filter_state(self, new_state: _State) -> _State:
        """Implement a common interface for filters."""
        fstate = FilterState(new_state)
        if self._only_numbers and not isinstance(fstate.state, Number):
            raise ValueError(f"State <{fstate.state}> is not a Number")

        filtered = self._filter_state(fstate)
        filtered.set_precision(self.filter_precision)

        if self._store_raw:
            self.states.append(copy(FilterState(new_state)))
        else:
            self.states.append(copy(filtered))
        new_state.state = filtered.state
        return new_state


@FILTERS.register(FILTER_NAME_RANGE)
class RangeFilter(Filter, SensorEntity):
    """Range filter.

    Determines if new state is in the range of upper_bound and lower_bound.
    If not inside, lower or upper bound is returned instead.
    """

    def __init__(
        self,
        *,
        entity: str,
        precision: int | None = None,
        lower_bound: float | None = None,
        upper_bound: float | None = None,
    ) -> None:
        """Initialize Filter.

        :param upper_bound: band upper bound
        :param lower_bound: band lower bound
        """
        super().__init__(
            FILTER_NAME_RANGE, DEFAULT_WINDOW_SIZE, precision=precision, entity=entity
        )
        self._lower_bound = lower_bound
        self._upper_bound = upper_bound
        self._stats_internal: Counter = Counter()

    @override
    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement the range filter."""

        # We can cast safely here thanks to self._only_numbers = True
        new_state_value = cast(float, new_state.state)

        if self._upper_bound is not None and new_state_value > self._upper_bound:
            self._stats_internal["erasures_up"] += 1

            _LOGGER.debug(
                "Upper outlier nr. %s in %s: %s",
                self._stats_internal["erasures_up"],
                self._entity,
                new_state,
            )
            new_state.state = self._upper_bound

        elif self._lower_bound is not None and new_state_value < self._lower_bound:
            self._stats_internal["erasures_low"] += 1

            _LOGGER.debug(
                "Lower outlier nr. %s in %s: %s",
                self._stats_internal["erasures_low"],
                self._entity,
                new_state,
            )
            new_state.state = self._lower_bound

        return new_state


@FILTERS.register(FILTER_NAME_OUTLIER)
class OutlierFilter(Filter, SensorEntity):
    """BASIC outlier filter.

    Determines if new state is in a band around the median.
    """

    def __init__(
        self,
        *,
        window_size: int,
        entity: str,
        radius: float,
        precision: int | None = None,
    ) -> None:
        """Initialize Filter.

        :param radius: band radius
        """
        super().__init__(
            FILTER_NAME_OUTLIER, window_size, precision=precision, entity=entity
        )
        self._radius = radius
        self._stats_internal: Counter = Counter()
        self._store_raw = True

    @override
    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement the outlier filter."""

        # We can cast safely here thanks to self._only_numbers = True
        previous_state_values = [cast(float, s.state) for s in self.states]
        new_state_value = cast(float, new_state.state)

        median = statistics.median(previous_state_values) if self.states else 0
        if (
            len(self.states) == self.states.maxlen
            and abs(new_state_value - median) > self._radius
        ):
            self._stats_internal["erasures"] += 1

            _LOGGER.debug(
                "Outlier nr. %s in %s: %s",
                self._stats_internal["erasures"],
                self._entity,
                new_state,
            )
            new_state.state = median
        return new_state


@FILTERS.register(FILTER_NAME_LOWPASS)
class LowPassFilter(Filter, SensorEntity):
    """BASIC Low Pass Filter."""

    def __init__(
        self,
        *,
        window_size: int,
        entity: str,
        time_constant: int,
        precision: int = DEFAULT_PRECISION,
        max_sub_interval: timedelta | None = None,
    ) -> None:
        """Initialize Filter."""
        super().__init__(
            FILTER_NAME_LOWPASS,
            window_size,
            precision=precision,
            entity=entity,
            max_sub_interval=max_sub_interval,
        )
        self._time_constant = time_constant
        self._unrounded: float | None = None

    @override
    def reset(self) -> None:
        """Reset filter."""
        super().reset()
        self._unrounded = None

    @override
    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement the low pass filter."""

        if self.states:
            new_weight = 1.0 / self._time_constant
            prev_weight = 1.0 - new_weight
            # Refreshes repeat the same input, so a rounded previous value could
            # stop the output short of it; without refreshes keep the old results
            if self.max_sub_interval is not None and self._unrounded is not None:
                prev_state_value = self._unrounded
            else:
                # We can cast safely here thanks to self._only_numbers = True
                prev_state_value = cast(float, self.states[-1].state)
            new_state_value = cast(float, new_state.state)
            new_state.state = (
                prev_weight * prev_state_value + new_weight * new_state_value
            )

        self._unrounded = cast(float, new_state.state)
        return new_state


@FILTERS.register(FILTER_NAME_TIME_SMA)
class TimeSMAFilter(Filter, SensorEntity):
    """Simple Moving Average (SMA) Filter.

    The window_size is determined by time, and SMA is time weighted.
    """

    def __init__(
        self,
        *,
        window_size: timedelta,
        entity: str,
        type: str,  # pylint: disable=redefined-builtin
        precision: int = DEFAULT_PRECISION,
        max_sub_interval: timedelta | None = None,
    ) -> None:
        """Initialize Filter.

        :param type: type of algorithm used to connect discrete values
        """
        super().__init__(
            FILTER_NAME_TIME_SMA,
            window_size,
            precision=precision,
            entity=entity,
            max_sub_interval=max_sub_interval,
        )
        self._time_window = window_size
        self.last_leak: FilterState | None = None
        self.queue = deque[FilterState]()
        # running time weighted sum of the queue, so a sample costs no pass over it
        self._queue_sum: float = 0

    def _leak(self, left_boundary: datetime) -> None:
        """Remove timeouted elements."""
        while self.queue:
            if self.queue[0].timestamp + self._time_window <= left_boundary:
                self.last_leak = self.queue.popleft()
                if self.queue:
                    self._queue_sum -= self._weighted(self.last_leak, self.queue[0])
                else:
                    # nothing left to weigh, so drop any rounding drift as well
                    self._queue_sum = 0
            else:
                return

    @override
    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement the Simple Moving Average filter."""

        self._leak(new_state.timestamp)
        if self.queue:
            self._queue_sum += self._weighted(self.queue[-1], new_state)
        self.queue.append(copy(new_state))

        # the stretch before the oldest queued sample is covered by the value that
        # left the window last, or by that oldest sample while nothing has left yet
        start = new_state.timestamp - self._time_window
        lead_state = self.last_leak if self.last_leak is not None else self.queue[0]
        # We can cast safely here thanks to self._only_numbers = True
        lead_value = cast(float, lead_state.state)
        lead_seconds = (self.queue[0].timestamp - start).total_seconds()
        moving_sum = lead_seconds * lead_value + self._queue_sum

        new_state.state = moving_sum / self._time_window.total_seconds()

        return new_state

    @staticmethod
    def _weighted(state: FilterState, until: FilterState) -> float:
        """Return the value of a state weighted by the time until the next one."""
        # The cast is safe, the base filter only lets numbers through
        return (until.timestamp - state.timestamp).total_seconds() * cast(
            float, state.state
        )


@FILTERS.register(FILTER_NAME_THROTTLE)
class ThrottleFilter(Filter, SensorEntity):
    """Throttle Filter.

    One sample per window.
    """

    def __init__(
        self, *, window_size: int, entity: str, precision: None = None
    ) -> None:
        """Initialize Filter."""
        super().__init__(
            FILTER_NAME_THROTTLE, window_size, precision=precision, entity=entity
        )
        self._only_numbers = False

    @override
    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement the throttle filter."""
        if not self.states or len(self.states) == self.states.maxlen:
            self.states.clear()
            self._skip_processing = False
        else:
            self._skip_processing = True

        return new_state


@FILTERS.register(FILTER_NAME_TIME_THROTTLE)
class TimeThrottleFilter(Filter, SensorEntity):
    """Time Throttle Filter.

    One sample per time period.
    """

    def __init__(
        self,
        *,
        window_size: timedelta,
        entity: str,
        precision: int | None = None,
        max_sub_interval: timedelta | None = None,
    ) -> None:
        """Initialize Filter."""
        super().__init__(
            FILTER_NAME_TIME_THROTTLE,
            window_size,
            precision=precision,
            entity=entity,
            max_sub_interval=max_sub_interval,
        )
        self._time_window = window_size
        self._last_emitted_at: datetime | None = None
        self._only_numbers = False

    @property
    @override
    def refresh_needed(self) -> bool:
        """Return whether a held back reading is still waiting to be emitted.

        Repeating a reading that was emitted would restart the window and hold
        back the next real reading.
        """
        return self.skip_processing

    @override
    def _filter_state(self, new_state: FilterState) -> FilterState:
        """Implement the filter."""
        window_start = new_state.timestamp - self._time_window
        if not self._last_emitted_at or self._last_emitted_at <= window_start:
            self._last_emitted_at = new_state.timestamp
            self._skip_processing = False
        else:
            self._skip_processing = True

        return new_state
