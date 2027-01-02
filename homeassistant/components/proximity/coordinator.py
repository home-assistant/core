"""Data update coordinator for the Proximity integration."""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
import logging
import math
from statistics import median
from typing import cast, override

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    DeviceTrackerEntityStateAttribute,
)
from homeassistant.components.person import (
    DOMAIN as PERSON_DOMAIN,
    PersonEntityStateAttribute,
)
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    ENTITY_ID_HOME,
    ZoneEntityStateAttribute,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_NAME,
    CONF_UNIT_OF_MEASUREMENT,
    CONF_ZONE,
    STATE_HOME,
    EntityStateAttribute,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    EventStateReportedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_state_report_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.location import distance as haversine_distance

from .const import (
    ATTR_DIR_OF_TRAVEL,
    ATTR_DIST_TO,
    ATTR_IN_IGNORED_ZONE,
    ATTR_NEAREST,
    ATTR_SPEED,
    CONF_IGNORED_ZONES,
    CONF_MIN_SPEED,
    CONF_TRACKED_ENTITIES,
    DEFAULT_DIR_OF_TRAVEL,
    DEFAULT_DIST_TO_ZONE,
    DEFAULT_MIN_SPEED,
    DEFAULT_NEAREST,
    DEFAULT_SPEED,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

type ProximityConfigEntry = ConfigEntry[ProximityDataUpdateCoordinator]

TRACKED_ENTITY_REMOVED_ISSUE_PREFIX = "tracked_entity_removed_"


def tracked_entity_removed_issue_id(config_entry_id: str, entity_id: str) -> str:
    """Return the id of the removed tracked entity issue of a config entry."""
    return f"{TRACKED_ENTITY_REMOVED_ISSUE_PREFIX}{config_entry_id}_{entity_id}"


@callback
def async_create_tracked_entity_removed_issue(
    hass: HomeAssistant, config_entry: ProximityConfigEntry, entity_id: str
) -> None:
    """Create a repair issue for a removed tracked entity."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        tracked_entity_removed_issue_id(config_entry.entry_id, entity_id),
        config_entry_id=config_entry.entry_id,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="tracked_entity_removed",
        translation_placeholders={"entity_id": entity_id, "name": config_entry.title},
    )


# Movement tuning

HISTORY_S: float = 600.0
"""Length (seconds) of the history used to compute the speed and the direction.

Samples older than this are dropped, so an entity whose tracker went silent
reads exactly 0 m/s at most HISTORY_S (10 minutes) after its last position
report, provided the decay timer keeps refreshing it."""

SAMPLE_INTERVAL_S: int = 60
"""Resolution of the history: only the latest position of each interval is
kept, so the result does not depend on how often the tracker reports and GPS
noise averages out instead of piling up."""

DIRECTION_MIN_DISTANCE_M: float = 50.0
"""The direction is measured against the most recent sample at least this far
from the current position (about the GPS noise level)."""

DIRECTION_MIN_AGE_S: float = 30.0
"""The direction reference sample must be at least this old."""

RADIAL_RATIO_THRESHOLD: float = 0.5
"""A movement is "towards" or "away_from" the zone when it brings the entity
closer to it, or further from it, by more than this fraction of the distance
travelled.  A movement along a circle around the zone changes the distance by
nothing, and one pointing at the zone or away from it by all of it.  In between
(for example when going around the zone) the last valid direction is
preserved instead."""

STATIONARY_WINDOW_S: float = 180.0
"""Time span checked by the stationary rule: an entity whose recent positions
all stay within a small radius is stationary, without waiting for the
HISTORY_S window to clear."""

STATIONARY_MIN_HISTORY_S: float = 150.0
"""The stationary rule needs positions covering at least this many seconds."""

STATIONARY_QUANTILE: float = 0.8
"""Share of recent positions that must be inside the stationary radius.  Using
a quantile instead of every position keeps isolated GPS outliers from defeating
the rule.  The radius is min_speed * STATIONARY_WINDOW_S / 2, i.e. the
displacement that an entity moving at min_speed would have around its median
position."""

STATIONARY_JUMP_FACTOR: float = 3.0
"""A position further than this many radii from the median position of the
stationary rule ends the stationary state at once.  GPS noise does not do that;
an entity that drives away does, even when it reports only once a minute."""

RECENT_INTERVAL_S: float = 3.0
"""Raw positions reported closer together than this replace each other, so that
a tracker reporting every second still covers STATIONARY_WINDOW_S."""

RECENT_MAX_SAMPLES: int = 120
"""Upper bound on the raw positions kept for the stationary rule."""

DECAY_INTERVAL_S: float = 120.0
"""Interval between two decay refreshes while a silent entity still has a
non-zero speed.  HISTORY_S / DECAY_INTERVAL_S = 5 refreshes are enough for the
speed to reach 0."""

_EARTH_RADIUS_M: float = 6_371_000.0


# Data structures


@dataclass
class PositionSample:
    """A single GPS position sample with its wall-clock timestamp."""

    timestamp: datetime
    latitude: float
    longitude: float


@dataclass
class EntityMovementState:
    """Per-entity movement state persisted across coordinator refreshes.

    Not exposed directly to sensors; sensors read from ProximityData.
    """

    name: str
    # History: the latest position of each SAMPLE_INTERVAL_S, oldest first.
    samples: list[PositionSample] = field(default_factory=list)
    # Raw recent positions, used by the stationary rule only.
    recent: deque[PositionSample] = field(
        default_factory=lambda: deque(maxlen=RECENT_MAX_SAMPLES)
    )
    # Number of positions ever recorded; speed is unknown until there are two.
    samples_seen: int = 0
    distance_to_zone: int | None = None
    speed: float | None = None
    direction: str | None = None
    # Preserved when movement is perpendicular to the zone vector.
    last_valid_direction: str | None = None
    # Set while in the monitored zone: the entity leaving it is moving away.
    was_in_zone: bool = False
    # Set from the moment the entity leaves the zone until its direction can be
    # computed from its movement, or it stops.
    departing: bool = False
    departed_at: datetime | None = None
    in_ignored_zone: bool = False


@dataclass
class ProximityData:
    """ProximityCoordinatorData class."""

    proximity: dict[str, str | int | float | None]
    entities: dict[str, dict[str, str | int | float | None]]


DEFAULT_PROXIMITY_DATA: dict[str, str | int | float | None] = {
    ATTR_DIST_TO: DEFAULT_DIST_TO_ZONE,
    ATTR_DIR_OF_TRAVEL: DEFAULT_DIR_OF_TRAVEL,
    ATTR_NEAREST: DEFAULT_NEAREST,
    ATTR_SPEED: DEFAULT_SPEED,
}


# Zone membership helpers (preserved from original)


def _tracked_in_zones(state: State) -> list[str] | None:
    """Return the zone membership of a tracked entity state.

    Only person and device_tracker entities report zone membership; each
    exposes it under its own platform enum.  Any other domain returns None.
    """
    if state.domain == PERSON_DOMAIN:
        return state.attributes.get(PersonEntityStateAttribute.IN_ZONES)
    if state.domain == DEVICE_TRACKER_DOMAIN:
        return state.attributes.get(DeviceTrackerEntityStateAttribute.IN_ZONES)
    return None


# Coordinator


class ProximityDataUpdateCoordinator(DataUpdateCoordinator[ProximityData]):
    """Proximity data update coordinator.

    Design

    The coordinator is event-driven (update_interval=None).  Distance is
    recomputed on every tracked-entity state-change event.  Speed and direction
    come from a history that keeps the latest position of each minute for the
    last HISTORY_S seconds, which makes them independent of the reporting rate
    of the tracker and robust to GPS noise.

    Speed
        Path length between consecutive history samples divided by the time
        elapsed since the oldest one, at most HISTORY_S.  The history also
        keeps the last known position of an entity that was silent or
        stationary for a long time, so that its next position shows a movement
        right away.  The speed is None until two positions have been recorded
        and reads 0 once the history is empty.  speed < min_speed ->
        "stationary".

    Stationary rule
        If 80 % of the positions of the last STATIONARY_WINDOW_S seconds lie
        within min_speed * STATIONARY_WINDOW_S / 2 metres of their median, the
        entity is stationary and its speed is 0, without waiting for the
        history to clear.

    Direction
        How much closer to the zone, or further from it, the entity got since
        the most recent sample at least DIRECTION_MIN_DISTANCE_M away, relative
        to the distance it travelled in between.  The reference follows the
        speed of the entity: a few seconds back in a car, tens of seconds on
        foot.  A movement that barely changes the distance to the zone (|ratio|
        <= RADIAL_RATIO_THRESHOLD), for example going around it, preserves the
        last valid direction, which handles the "orbiting" case without
        introducing a new state.

    Decay
        When a position arrives and the speed is > 0, a one-shot timer
        (async_call_later) is scheduled for DECAY_INTERVAL_S seconds.  On fire
        it refreshes, so that old samples expire, and reschedules itself while
        the speed is still > 0.  The timer is cancelled as soon as the next
        position arrives.  Timers only run while there is something left to
        decay and stop once the speed is exactly 0, which happens at most
        HISTORY_S after the last position report.
    """

    config_entry: ProximityConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: ProximityConfigEntry) -> None:
        """Initialize the Proximity coordinator."""
        self.ignored_zone_ids: list[str] = config_entry.options[CONF_IGNORED_ZONES]
        self.tracked_entities: list[str] = config_entry.options[CONF_TRACKED_ENTITIES]
        self.proximity_zone_id: str = config_entry.options[CONF_ZONE]
        self.unit_of_measurement: str = config_entry.options.get(
            CONF_UNIT_OF_MEASUREMENT, hass.config.units.length_unit
        )
        self.speed_threshold: float = float(
            config_entry.options.get(CONF_MIN_SPEED, DEFAULT_MIN_SPEED)
        )
        self.entity_mapping: dict[str, list[str]] = defaultdict(list)

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=config_entry.title,
            # Event-driven only; decay is handled by async_call_later timers.
            update_interval=None,
            always_update=False,
        )

        self.data = ProximityData(dict(DEFAULT_PROXIMITY_DATA), {})

        # Per-entity movement history.
        self._movement: dict[str, EntityMovementState] = {}
        # One pending decay timer per entity; value is the cancel callback.
        self._decay_timers: dict[str, CALLBACK_TYPE] = {}
        # Tracked persons by the tracker they currently come from, and the
        # listener of the unchanged reports of these trackers.
        self._person_sources: dict[str, list[str]] = {}
        self._unsub_person_sources: CALLBACK_TYPE | None = None

    # Public helpers

    @callback
    def async_add_entity_mapping(self, tracked_entity_id: str, entity_id: str) -> None:
        """Register a tracked-entity -> proximity-sensor mapping."""
        self.entity_mapping[tracked_entity_id].append(entity_id)

    @callback
    def async_update_entity_mapping(
        self, tracked_entity_id: str, old_entity_id: str, new_entity_id: str
    ) -> None:
        """Update the proximity entity mapping of a renamed proximity entity."""
        entity_ids = self.entity_mapping[tracked_entity_id]
        entity_ids[entity_ids.index(old_entity_id)] = new_entity_id

    # Event handlers

    async def async_check_proximity_state_change(
        self,
        event: Event[EventStateChangedData],
    ) -> None:
        """Handle a state change of a tracked entity."""
        new_state = event.data["new_state"]
        await self._async_handle_position(
            event.data["entity_id"],
            new_state,
            new_state.last_updated if new_state else None,
        )

    async def async_check_proximity_state_reported(
        self,
        event: Event[EventStateReportedData],
    ) -> None:
        """Handle a tracked entity reporting an unchanged position."""
        await self._async_handle_position(
            event.data["entity_id"],
            event.data["new_state"],
            event.data["last_reported"],
        )

    async def async_check_source_reported(
        self,
        event: Event[EventStateReportedData],
    ) -> None:
        """Handle an unchanged report of the tracker a tracked person comes from."""
        for person_id in list(self._person_sources.get(event.data["entity_id"], [])):
            await self._async_handle_position(
                person_id, event.data["new_state"], event.data["last_reported"]
            )

    @callback
    def _async_update_person_sources(self) -> None:
        """Listen to the unchanged reports of the trackers of the tracked persons.

        A person only follows the changes of its trackers, so an identical
        report of the tracker it comes from never reaches it.
        """
        sources: dict[str, list[str]] = {}
        for entity_id in self.tracked_entities:
            state = self.hass.states.get(entity_id)
            if (
                state is not None
                and state.domain == PERSON_DOMAIN
                and (source := state.attributes.get(PersonEntityStateAttribute.SOURCE))
            ):
                sources.setdefault(source, []).append(entity_id)

        changed = sources.keys() != self._person_sources.keys()
        self._person_sources = sources
        if not changed:
            return
        if self._unsub_person_sources is not None:
            self._unsub_person_sources()
            self._unsub_person_sources = None
        if sources:
            self._unsub_person_sources = async_track_state_report_event(
                self.hass, list(sources), self.async_check_source_reported
            )

    async def _async_handle_position(
        self, entity_id: str, state: State | None, timestamp: datetime | None
    ) -> None:
        """Record the position reported by a tracked entity and refresh."""
        # The decay timer is rescheduled below if there is still speed to decay.
        self._cancel_decay(entity_id)

        if state is not None and timestamp is not None:
            lat = state.attributes.get(EntityStateAttribute.LATITUDE)
            lon = state.attributes.get(EntityStateAttribute.LONGITUDE)
            if lat is not None and lon is not None:
                self._add_position_sample(entity_id, float(lat), float(lon), timestamp)

        await self.async_refresh()

        # Only entities with speed left to decay get a timer.
        if self._has_speed_to_decay(entity_id):
            self._schedule_decay(entity_id)

    async def async_check_tracked_entity_change(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Handle entity-registry updates for tracked entities."""
        data = event.data
        if data["action"] == "remove":
            async_create_tracked_entity_removed_issue(
                self.hass, self.config_entry, data["entity_id"]
            )

        if data["action"] == "update" and "entity_id" in data["changes"]:
            old_id: str = data["old_entity_id"]
            new_id: str = data["entity_id"]

            # Migrate the movement history to the renamed entity.  The pending
            # decay timer is bound to the old entity id, so drop it; the entry
            # is reloaded right after.
            self._cancel_decay(old_id)
            if old_id in self._movement:
                self._movement[new_id] = self._movement.pop(old_id)

            self.hass.config_entries.async_update_entry(
                self.config_entry,
                options={
                    **self.config_entry.options,
                    CONF_TRACKED_ENTITIES: [
                        e for e in (*self.tracked_entities, new_id) if e != old_id
                    ],
                },
            )

    # Decay timer management

    def _has_speed_to_decay(self, entity_id: str) -> bool:
        """Return whether *entity_id* still has a speed or a departure to expire."""
        mov = self._movement.get(entity_id)
        return mov is not None and (
            (mov.speed is not None and mov.speed > 0) or mov.departing
        )

    def _schedule_decay(self, entity_id: str) -> None:
        """Schedule a decay refresh for *entity_id* after DECAY_INTERVAL_S seconds.

        Any previously scheduled timer for this entity is cancelled first so
        only one timer per entity is ever live.
        """
        self._cancel_decay(entity_id)
        if self._shutdown_requested:
            return

        @callback
        def _on_decay(_now: datetime) -> None:
            # Remove from dict before creating the task so _cancel_decay called
            # from inside _async_decay_entity (via async_check_proximity_*) is
            # a no-op and doesn't try to cancel an already-fired timer.
            self._decay_timers.pop(entity_id, None)
            self.hass.async_create_task(
                self._async_decay_entity(entity_id),
                name=f"proximity_decay_{entity_id}",
            )

        self._decay_timers[entity_id] = async_call_later(
            self.hass, DECAY_INTERVAL_S, _on_decay
        )
        _LOGGER.debug(
            "%s: decay timer scheduled for %s (%.0f s)",
            self.name,
            entity_id,
            DECAY_INTERVAL_S,
        )

    def _cancel_decay(self, entity_id: str) -> None:
        """Cancel any pending decay timer for *entity_id*."""
        if cancel := self._decay_timers.pop(entity_id, None):
            cancel()

    async def _async_decay_entity(self, entity_id: str) -> None:
        """Refresh so that old samples expire, then reschedule if needed.

        Called by the decay timer.  Nothing is added to the history: as the
        samples that recorded the last movement age out of the HISTORY_S window
        the speed falls, reaching 0 when none is left.
        """
        await self.async_refresh()

        # Keep decaying until the speed has fully dropped to 0.
        if self._has_speed_to_decay(entity_id):
            self._schedule_decay(entity_id)

    # Zone membership (preserved from original)

    def _tracked_entity_in_zone(self, zone: State, tracked_entity_state: State) -> bool:
        """Return whether the tracked entity is currently in the proximity zone.

        Modern entity-based trackers and person entities always report zone
        membership authoritatively in the ``in_zones`` attribute (a list of
        zone entity IDs), so a present, empty list genuinely means "in no zone".

        The state-based fallback below is a temporary shim for two deprecated
        producers whose ``in_zones`` cannot be trusted as authoritative:

        - Legacy (non-entity) device trackers omit ``in_zones`` entirely
          (deprecated, removed in HA Core 2027.5).
        - Trackers using the deprecated ``location_name`` report an empty
          ``in_zones`` while their state still names their location
          (deprecated, removed in HA Core 2027.7).

        For both, an empty or absent ``in_zones`` does not imply "in no zone",
        so we fall back to matching the tracked entity state against the zone's
        friendly name, plus an explicit home-zone check.  Once both deprecations
        are gone, ``in_zones`` is authoritative and this method should reduce to
        the membership check alone.
        """
        if in_zones := _tracked_in_zones(tracked_entity_state):
            return zone.entity_id in in_zones

        # Remove once legacy device trackers (2027.5) and location_name (2027.7)
        # are gone; see detailed comment above.
        zone_friendly_name = zone.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        return (
            zone_friendly_name is not None
            and tracked_entity_state.state.lower() == zone_friendly_name.lower()
        ) or (
            tracked_entity_state.state == STATE_HOME
            and zone.entity_id == ENTITY_ID_HOME
        )

    # Position sample management

    def _add_position_sample(
        self,
        entity_id: str,
        latitude: float,
        longitude: float,
        timestamp: datetime,
    ) -> None:
        """Record a position of *entity_id*, lazily creating its state.

        *timestamp* is the time the position was reported (the state's
        ``last_updated``), not the time it is processed, so that processing
        delays and restored states do not distort the computed speed.
        """
        if entity_id not in self._movement:
            self._movement[entity_id] = EntityMovementState(name="")
        self._record_sample(
            self._movement[entity_id], PositionSample(timestamp, latitude, longitude)
        )

    @staticmethod
    def _record_sample(mov: EntityMovementState, sample: PositionSample) -> None:
        """Add *sample* to the history, keeping one sample per interval.

        A position reported in the same SAMPLE_INTERVAL_S interval as the
        newest history sample replaces it, so the history always ends with the
        latest known position.
        """
        # A position that is not newer than the latest known one is a duplicate
        # (reported again after it was used to seed the history) or a stale one.
        if mov.samples and sample.timestamp <= mov.samples[-1].timestamp:
            return

        mov.samples_seen += 1

        # The newest position always replaces the last one until it is at least
        # RECENT_INTERVAL_S after the one before.
        if (
            len(mov.recent) > 1
            and (sample.timestamp - mov.recent[-2].timestamp).total_seconds()
            < RECENT_INTERVAL_S
        ):
            mov.recent[-1] = sample
        else:
            mov.recent.append(sample)

        # The first two positions are kept apart even within the same interval:
        # the first one is the reference of the movement to come.
        interval = int(sample.timestamp.timestamp() // SAMPLE_INTERVAL_S)
        if (
            len(mov.samples) > 1
            and int(mov.samples[-1].timestamp.timestamp() // SAMPLE_INTERVAL_S)
            == interval
        ):
            mov.samples[-1] = sample
        else:
            mov.samples.append(sample)

    # Distance

    def _calc_distance_to_zone(
        self,
        zone: State,
        tracked_entity_state: State,
        latitude: float | None,
        longitude: float | None,
    ) -> int | None:
        """Return distance from the entity to the zone edge in metres.

        Returns 0 when the entity is inside the zone (using authoritative zone
        membership where available, with a legacy fallback - see
        _tracked_entity_in_zone).  Returns None when no coordinates are
        available and the entity is not inside the zone.
        """
        if self._tracked_entity_in_zone(zone, tracked_entity_state):
            _LOGGER.debug(
                "%s: %s in zone -> distance=0",
                self.name,
                tracked_entity_state.entity_id,
            )
            return 0

        if latitude is None or longitude is None:
            _LOGGER.debug(
                "%s: %s has no coordinates -> distance=None",
                self.name,
                tracked_entity_state.entity_id,
            )
            return None

        distance_to_centre = haversine_distance(
            zone.attributes[EntityStateAttribute.LATITUDE],
            zone.attributes[EntityStateAttribute.LONGITUDE],
            latitude,
            longitude,
        )
        # Zones always have lat/lon, so distance_to_centre is never None here.
        assert distance_to_centre is not None

        zone_radius: float = zone.attributes[ZoneEntityStateAttribute.RADIUS]
        if zone_radius >= distance_to_centre:
            return 0
        return round(distance_to_centre - zone_radius)

    # Speed and stationarity

    @staticmethod
    def _prune_history(mov: EntityMovementState, now: datetime) -> None:
        """Drop the samples that fell out of the history windows.

        The last known position of an entity is kept even when it is older than
        the history, so that the next position it reports has a reference:
        without it, an entity that starts moving after a long silence would
        have no history to show it.

        - With no recent sample at all, only the newest sample is kept.
        - With a single recent sample that was reported after a gap of at least
          HISTORY_S, the sample before the gap is kept as its reference.
        - Otherwise the expired samples are dropped, so that the speed of an
          entity that stopped reporting falls to 0 as its samples age out.
        """
        samples = mov.samples
        fresh = [
            index
            for index, sample in enumerate(samples)
            if (now - sample.timestamp).total_seconds() < HISTORY_S
        ]
        if not fresh:
            first = max(len(samples) - 1, 0)
        else:
            first = fresh[0]
            if (
                len(fresh) < 2
                and first > 0
                and (
                    samples[first].timestamp - samples[first - 1].timestamp
                ).total_seconds()
                >= HISTORY_S
            ):
                first -= 1
        mov.samples = samples[first:]
        while (
            mov.recent
            and (now - mov.recent[0].timestamp).total_seconds() > STATIONARY_WINDOW_S
        ):
            mov.recent.popleft()

    @staticmethod
    def _calc_speed(
        samples: list[PositionSample], now: datetime, samples_seen: int
    ) -> tuple[float | None, float | None]:
        """Return the speed (m/s) over the history at time *now*, twice.

        The first value is the average speed: the length of the path through the
        history samples divided by the time elapsed since the oldest of them.
        Time without a new sample counts as time without movement, so it keeps
        falling while the tracker is silent and is 0 once every sample but the
        last known position has expired.

        The second value, used to tell whether the entity is moving, divides by
        at most HISTORY_S.  It only differs when the oldest sample is the last
        known position kept by _prune_history across a long silence: the
        movement is then assumed to have happened within the history window, so
        that a displacement larger than the GPS noise is not diluted by hours
        of silence.

        Both are None while fewer than two positions have ever been recorded.
        """
        if len(samples) < 2:
            return (0.0, 0.0) if samples_seen >= 2 else (None, None)

        path = sum(
            haversine_distance(
                previous.latitude,
                previous.longitude,
                current.latitude,
                current.longitude,
            )
            or 0.0
            for previous, current in pairwise(samples)
        )
        elapsed = (now - samples[0].timestamp).total_seconds()
        return (
            (path / elapsed, path / min(elapsed, HISTORY_S))
            if elapsed > 0
            else (0.0, 0.0)
        )

    @staticmethod
    def _is_stationary(
        recent: deque[PositionSample], now: datetime, radius: float
    ) -> bool:
        """Return whether the recent positions stay within *radius* metres.

        True when STATIONARY_QUANTILE of the positions reported during the last
        STATIONARY_WINDOW_S seconds lie within *radius* of their median, at
        least one of the two newest ones is too, the newest is not further than
        STATIONARY_JUMP_FACTOR * *radius*, and the first and the last of them
        are at least STATIONARY_MIN_HISTORY_S seconds apart.
        """
        points = [
            sample
            for sample in recent
            if (now - sample.timestamp).total_seconds() <= STATIONARY_WINDOW_S
        ]
        if (
            len(points) < 2
            or (points[-1].timestamp - points[0].timestamp).total_seconds()
            < STATIONARY_MIN_HISTORY_S
        ):
            return False

        newest = points[-1]
        offsets = [
            ProximityDataUpdateCoordinator._to_cartesian(
                newest.latitude, newest.longitude, point.latitude, point.longitude
            )
            for point in points
        ]
        centre_x = median(x for x, _ in offsets)
        centre_y = median(y for _, y in offsets)
        distances = sorted(math.hypot(x - centre_x, y - centre_y) for x, y in offsets)

        # At least one of the two newest positions must be inside the area too:
        # two positions in a row far from the others are a departure, not noise
        # (a single outlier is), and so is a position very far from them.
        newest_distances = [
            math.hypot(x - centre_x, y - centre_y) for x, y in offsets[-2:]
        ]
        # Nearest-rank quantile; the epsilon keeps 0.8 * 5 from rounding up.
        rank = math.ceil(STATIONARY_QUANTILE * len(distances) - 1e-9)
        return (
            distances[rank - 1] <= radius
            and min(newest_distances) <= radius
            and newest_distances[-1] <= STATIONARY_JUMP_FACTOR * radius
        )

    # Direction

    @staticmethod
    def _to_cartesian(
        ref_lat: float, ref_lon: float, lat: float, lon: float
    ) -> tuple[float, float]:
        """Equirectangular projection centred on (ref_lat, ref_lon) -> metres.

        x grows eastward, y grows northward.  Accurate enough for the
        distances (< ~100 km) typical of proximity zones.
        """
        cos_ref = math.cos(math.radians(ref_lat))
        # Shortest signed difference, so that it is small across the antimeridian.
        longitude_delta = (lon - ref_lon + 180.0) % 360.0 - 180.0
        x = math.radians(longitude_delta) * cos_ref * _EARTH_RADIUS_M
        y = math.radians(lat - ref_lat) * _EARTH_RADIUS_M
        return x, y

    def _calc_direction(
        self,
        name: str,
        samples: list[PositionSample],
        now: datetime,
        zone_lat: float,
        zone_lon: float,
        last_valid: str | None,
    ) -> str | None:
        """Resolve direction from the change of the distance to the zone.

        The movement is measured from a reference: the most recent earlier
        sample that is at least DIRECTION_MIN_AGE_S old and
        DIRECTION_MIN_DISTANCE_M away from the current position, so the
        displacement always stands out from the GPS noise.  It is close in time
        for a fast entity and further back for a slow one.

        ratio = (distance of the reference to the zone
                 - distance of the current position to the zone)
                / distance travelled from the reference

        It is between -1 (straight away from the zone) and 1 (straight at it),
        by the triangle inequality, and is 0 along a circle around the zone.
        Being made of distances only, it is exact at any distance from the
        zone, which a projection on a local plane is not.

          ratio > +RADIAL_RATIO_THRESHOLD  ->  "towards"
          ratio < -RADIAL_RATIO_THRESHOLD  ->  "away_from"
          otherwise                        ->  *last_valid*, unchanged.

        *last_valid* is also returned when there is no reference sample yet, or
        when a distance cannot be computed (nearly antipodal points).
        """
        last = samples[-1]
        for reference in reversed(samples[:-1]):
            if (now - reference.timestamp).total_seconds() < DIRECTION_MIN_AGE_S:
                continue
            travelled = haversine_distance(
                reference.latitude, reference.longitude, last.latitude, last.longitude
            )
            if travelled is not None and travelled >= DIRECTION_MIN_DISTANCE_M:
                break
        else:
            return last_valid

        reference_distance = haversine_distance(
            zone_lat, zone_lon, reference.latitude, reference.longitude
        )
        distance = haversine_distance(zone_lat, zone_lon, last.latitude, last.longitude)
        if reference_distance is None or distance is None:
            return last_valid

        ratio = (reference_distance - distance) / travelled
        if abs(ratio) <= RADIAL_RATIO_THRESHOLD:
            _LOGGER.debug(
                "%s: distance to the zone barely changed (ratio=%.2f) -> keeping '%s'",
                name,
                ratio,
                last_valid,
            )
            return last_valid

        return "towards" if ratio > 0 else "away_from"

    # Core update

    @override
    async def _async_update_data(self) -> ProximityData:
        """Recalculate proximity data for every tracked entity.

        Called on every state-change event and on every decay-timer tick.

        Correctness properties

        * entities_data is built from scratch on every run - no partial
          mutation of self.data, so self.data stays fully consistent after
          each successful update even if an exception is raised midway.
        * Distance uses _tracked_entity_in_zone (authoritative in_zones
          attribute with legacy fallback) then raw GPS coordinates.
        * Speed and direction use a one-sample-per-minute history, not a
          snapshot of two consecutive states, so they are stable against
          GPS noise and independent of the tracker's reporting rate.
        """
        self._async_update_person_sources()

        if (zone_state := self.hass.states.get(self.proximity_zone_id)) is None:
            _LOGGER.debug(
                "%s: zone %s does not exist -> reset",
                self.name,
                self.proximity_zone_id,
            )
            for entity_id in list(self._decay_timers):
                self._cancel_decay(entity_id)
            self._movement.clear()
            return ProximityData(dict(DEFAULT_PROXIMITY_DATA), {})

        zone_lat: float = zone_state.attributes[EntityStateAttribute.LATITUDE]
        zone_lon: float = zone_state.attributes[EntityStateAttribute.LONGITUDE]
        now = dt_util.utcnow()

        # Build fresh - never mutate self.data in place.
        entities_data: dict[str, dict[str, str | int | float | None]] = {}

        for entity_id in self.tracked_entities:
            tracked_state = self.hass.states.get(entity_id)
            if tracked_state is None:
                self._movement.pop(entity_id, None)
                self._cancel_decay(entity_id)
                _LOGGER.debug("%s: %s does not exist -> skipped", self.name, entity_id)
                continue

            # Lazily initialise movement state and seed with current position.
            if entity_id not in self._movement:
                _LOGGER.debug("%s: %s is new -> add", self.name, entity_id)
                self._movement[entity_id] = EntityMovementState(name=tracked_state.name)
                lat = tracked_state.attributes.get(EntityStateAttribute.LATITUDE)
                lon = tracked_state.attributes.get(EntityStateAttribute.LONGITUDE)
                if lat is not None and lon is not None:
                    self._record_sample(
                        self._movement[entity_id],
                        PositionSample(
                            timestamp=tracked_state.last_reported,
                            latitude=float(lat),
                            longitude=float(lon),
                        ),
                    )

            mov = self._movement[entity_id]
            mov.name = tracked_state.name

            # Distance
            lat = tracked_state.attributes.get(EntityStateAttribute.LATITUDE)
            lon = tracked_state.attributes.get(EntityStateAttribute.LONGITUDE)
            dist = self._calc_distance_to_zone(
                zone_state,
                tracked_state,
                float(lat) if lat is not None else None,
                float(lon) if lon is not None else None,
            )
            mov.distance_to_zone = dist

            # Speed
            self._prune_history(mov, now)
            mov.speed, moving_speed = self._calc_speed(
                mov.samples, now, mov.samples_seen
            )
            in_small_area = mov.speed is not None and self._is_stationary(
                mov.recent, now, self.speed_threshold * STATIONARY_WINDOW_S / 2
            )
            if in_small_area:
                mov.speed = moving_speed = 0.0
                # The movement before the stop must not come back when its
                # recent positions expire: keep the last one as the reference.
                mov.samples = mov.samples[-1:]

            # Direction
            if dist == 0:
                direction: str | None = "arrived"
                # Arriving is not a movement: forget the previous direction so
                # it cannot resurface when the entity leaves the zone again.
                mov.last_valid_direction = None
                mov.was_in_zone = True
                mov.departing = False
            elif dist is None:
                direction = None
            else:
                # An entity that leaves the zone is moving away from it, even
                # when its speed is not known yet or what it did before it
                # arrived points elsewhere.
                if mov.was_in_zone and not in_small_area:
                    mov.departing = True
                    mov.was_in_zone = False
                    mov.departed_at = mov.samples[-1].timestamp if mov.samples else now
                # The departure is over when the entity stopped (its speed is 0, see
                # above) or when its last position is as old as the history.
                if mov.departing and (
                    mov.speed == 0.0
                    or (now - mov.samples[-1].timestamp).total_seconds() >= HISTORY_S
                ):
                    mov.departing = False

                if mov.departing:
                    direction = "away_from"
                    # Only the movement since the exit can tell otherwise.
                    movement = self._calc_direction(
                        mov.name,
                        [
                            sample
                            for sample in mov.samples
                            if sample.timestamp >= (mov.departed_at or now)
                        ],
                        now,
                        zone_lat,
                        zone_lon,
                        None,
                    )
                    if movement is not None:
                        mov.departing = False
                        mov.last_valid_direction = direction = movement
                elif moving_speed is None:
                    direction = None
                elif moving_speed < self.speed_threshold:
                    direction = "stationary"
                else:
                    direction = self._calc_direction(
                        mov.name,
                        mov.samples,
                        now,
                        zone_lat,
                        zone_lon,
                        mov.last_valid_direction,
                    )
                    if direction is not None:
                        mov.last_valid_direction = direction
                if not mov.departing and direction in ("towards", "away_from"):
                    mov.was_in_zone = False

            mov.direction = direction

            # Ignored-zone flag
            mov.in_ignored_zone = (
                f"{ZONE_DOMAIN}.{tracked_state.state.lower()}" in self.ignored_zone_ids
            )

            entities_data[entity_id] = {
                ATTR_NAME: mov.name,
                ATTR_DIST_TO: mov.distance_to_zone,
                ATTR_DIR_OF_TRAVEL: mov.direction,
                ATTR_SPEED: (
                    round(mov.speed, 2)
                    if mov.speed is not None and lat is not None and lon is not None
                    else None
                ),
                ATTR_IN_IGNORED_ZONE: mov.in_ignored_zone,
            }

            _LOGGER.debug(
                "%s: %-40s  dist=%-8s  speed=%s m/s  dir=%s",
                self.name,
                entity_id,
                mov.distance_to_zone,
                mov.speed,
                mov.direction,
            )

        # Legacy proximity sensor (nearest non-ignored entity)
        proximity_data: dict[str, str | int | float | None] = dict(
            DEFAULT_PROXIMITY_DATA
        )

        for entity_data in entities_data.values():
            if entity_data[ATTR_IN_IGNORED_ZONE] or entity_data[ATTR_DIST_TO] is None:
                continue

            current_dist = cast(int, entity_data[ATTR_DIST_TO])

            if isinstance(proximity_data[ATTR_DIST_TO], str):
                # First eligible entity (sentinel is a str "not set").
                _LOGGER.debug("set first entity_data: %s", entity_data)
                proximity_data = {
                    ATTR_DIST_TO: current_dist,
                    ATTR_DIR_OF_TRAVEL: entity_data[ATTR_DIR_OF_TRAVEL],
                    ATTR_NEAREST: str(entity_data[ATTR_NAME]),
                    ATTR_SPEED: entity_data[ATTR_SPEED],
                }
                continue

            nearest_dist = cast(int, proximity_data[ATTR_DIST_TO])

            if nearest_dist > current_dist:
                _LOGGER.debug("set closer entity_data: %s", entity_data)
                proximity_data = {
                    ATTR_DIST_TO: current_dist,
                    ATTR_DIR_OF_TRAVEL: entity_data[ATTR_DIR_OF_TRAVEL],
                    ATTR_NEAREST: str(entity_data[ATTR_NAME]),
                    ATTR_SPEED: entity_data[ATTR_SPEED],
                }
            elif nearest_dist == current_dist:
                _LOGGER.debug("set equally close entity_data: %s", entity_data)
                proximity_data[ATTR_NEAREST] = (
                    f"{proximity_data[ATTR_NEAREST]}, {entity_data[ATTR_NAME]!s}"
                )

        return ProximityData(proximity_data, entities_data)

    # Lifecycle

    @override
    async def async_shutdown(self) -> None:
        """Cancel all pending decay timers before shutting down."""
        for entity_id in list(self._decay_timers):
            self._cancel_decay(entity_id)
        if self._unsub_person_sources is not None:
            self._unsub_person_sources()
            self._unsub_person_sources = None
        await super().async_shutdown()

    # Issue reporting
