"""Support for the definition of zones."""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from functools import partial
import logging
from operator import attrgetter
import sys
from typing import Any, Self, cast, override

import probatio

from homeassistant import config_entries
from homeassistant.components.labs import async_is_preview_feature_enabled
from homeassistant.const import (
    CONF_ICON,
    CONF_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    DEFAULT_RADIUS,
    EVENT_CORE_CONFIG_UPDATE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import (
    collection,
    config_validation as cv,
    entity_component,
    event,
    storage,
)
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.typing import ConfigType, VolDictType
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.location import distance

from .const import (
    _DEPRECATED_ATTR_PASSIVE as _DEPRECATED_ATTR_PASSIVE,
    _DEPRECATED_ATTR_RADIUS as _DEPRECATED_ATTR_RADIUS,
    CONF_PASSIVE,
    DATA_ZONE,
    DOMAIN,
    HOME_ZONE,
    PREVIEW_FEATURE_IMPROVED_PRESENCE_DETECTION,
    ZoneEntityStateAttribute,
    ZoneRelation,
)
from .services import ZoneService, async_setup_services

_DEPRECATED_SERVICE_RELOAD = DeprecatedConstantEnum(ZoneService.RELOAD, "2028.2.0")

_LOGGER = logging.getLogger(__name__)

DEFAULT_PASSIVE = False

ENTITY_ID_FORMAT = "zone.{}"
ENTITY_ID_HOME = ENTITY_ID_FORMAT.format(HOME_ZONE)

ICON_HOME = "mdi:home"
ICON_IMPORT = "mdi:import"

CREATE_FIELDS: VolDictType = {
    probatio.Required(CONF_NAME): cv.string,
    probatio.Required(CONF_LATITUDE): cv.latitude,
    probatio.Required(CONF_LONGITUDE): cv.longitude,
    probatio.Optional(CONF_RADIUS, default=DEFAULT_RADIUS): probatio.Coerce(float),
    probatio.Optional(CONF_PASSIVE, default=DEFAULT_PASSIVE): cv.boolean,
    probatio.Optional(CONF_ICON): cv.icon,
}


UPDATE_FIELDS: VolDictType = {
    probatio.Optional(CONF_NAME): cv.string,
    probatio.Optional(CONF_LATITUDE): cv.latitude,
    probatio.Optional(CONF_LONGITUDE): cv.longitude,
    probatio.Optional(CONF_RADIUS): probatio.Coerce(float),
    probatio.Optional(CONF_PASSIVE): cv.boolean,
    probatio.Optional(CONF_ICON): cv.icon,
}

__all__ = [
    "ATTR_PASSIVE",
    "ATTR_RADIUS",
    "CONF_ICON",
    "CONF_LATITUDE",
    "CONF_LONGITUDE",
    "CONF_NAME",
    "CONF_PASSIVE",
    "CONF_RADIUS",
    "CREATE_FIELDS",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "ENTITY_ID_HOME",
    "HOME_ZONE",
    "ICON_IMPORT",
    "PREVIEW_FEATURE_IMPROVED_PRESENCE_DETECTION",
    "SERVICE_RELOAD",
    "UPDATE_FIELDS",
    "Zone",
    "ZoneEntityStateAttribute",
    "ZoneRelation",
    "ZoneService",
    "ZoneStorageCollection",
    "async_active_zone",
    "async_add_imported_zone",
    "async_get_enclosing_zones",
    "async_in_zones",
    "async_is_improved_presence_detection_enabled",
    "zone_relation",
]


def empty_value(value: Any) -> Any:
    """Test if the user has the default config value from adding "zone:"."""
    if isinstance(value, dict) and len(value) == 0:
        return []

    raise probatio.Invalid("Not a default value")


CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Optional(DOMAIN, default=[]): probatio.Any(
            probatio.All(probatio.EnsureList(), [probatio.Schema(CREATE_FIELDS)]),
            empty_value,
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

STORAGE_KEY = DOMAIN
STORAGE_VERSION = 1

ENTITY_ID_SORTER = attrgetter("entity_id")

ZONE_ENTITY_IDS = "zone_entity_ids"

DATA_ZONE_ENTITY_IDS: HassKey[list[str]] = HassKey(ZONE_ENTITY_IDS)


@dataclass(slots=True)
class ZoneData:
    """Runtime data for the zone integration."""

    component: entity_component.EntityComponent[Zone]
    storage_collection: ZoneStorageCollection
    yaml_collection: collection.IDLessCollection


@callback
def async_is_improved_presence_detection_enabled(hass: HomeAssistant) -> bool:
    """Return if the improved presence detection labs feature is enabled."""
    return async_is_preview_feature_enabled(
        hass, DOMAIN, PREVIEW_FEATURE_IMPROVED_PRESENCE_DETECTION
    )


def _zone_relation(
    zone_dist: float, zone_radius: float, radius: float | None
) -> ZoneRelation:
    """Return the relation between an accuracy circle and a zone.

    A missing, zero or negative radius is treated as an exact point.
    """
    radius = max(radius or 0, 0)
    if zone_dist - radius >= zone_radius:
        return ZoneRelation.SEPARATED
    if zone_dist + radius <= zone_radius:
        return ZoneRelation.CONTAINED
    return ZoneRelation.OVERLAPPING


def zone_relation(
    zone: State, latitude: float, longitude: float, radius: float | None = 0
) -> ZoneRelation | None:
    """Return the relation between an accuracy circle and the given zone.

    Returns None if the zone is unavailable or the relation cannot be
    calculated.

    Async friendly.
    """
    if zone.state == STATE_UNAVAILABLE:
        return None

    zone_dist = distance(
        latitude,
        longitude,
        zone.attributes[EntityStateAttribute.LATITUDE],
        zone.attributes[EntityStateAttribute.LONGITUDE],
    )

    if (
        zone_dist is None
        or (zone_radius := zone.attributes[ZoneEntityStateAttribute.RADIUS]) is None
    ):
        return None
    return _zone_relation(zone_dist, zone_radius, radius)


def async_in_zones(
    hass: HomeAssistant,
    latitude: float,
    longitude: float,
    radius: float = 0,
    previous_in_zones: Collection[str] = (),
    *,
    force_overlap: bool = False,
) -> tuple[State | None, list[str]]:
    """Find zones which contain the given latitude and longitude.

    Returns a tuple of the active zone and a list of all zones which contain the
    given latitude and longitude. The active zone is the smallest containing
    zone, using distance to the zone center as a tie breaker. The list of zones
    is sorted by radius and then by distance so that the smallest and closest
    zone is first.

    By default, a zone contains the location if the accuracy circle overlaps
    the zone. If improved presence detection is enabled, a zone contains the
    location if the accuracy circle is fully contained in the zone, or if it
    overlaps the zone and the zone is in previous_in_zones. If force_overlap is
    set, the default is used regardless of improved presence detection.

    This method must be run in the event loop.
    """
    min_radius: float = sys.maxsize
    min_dist: float = sys.maxsize
    active_zone: State | None = None
    zones: list[tuple[str, float, float]] = []
    containment = not force_overlap and async_is_improved_presence_detection_enabled(
        hass
    )

    # This can be called before async_setup by device tracker
    zone_entity_ids = hass.data.get(DATA_ZONE_ENTITY_IDS, ())

    for entity_id in zone_entity_ids:
        if (
            not (zone := hass.states.get(entity_id))
            # Skip unavailable zones
            or zone.state == STATE_UNAVAILABLE
        ):
            continue
        zone_attrs = zone.attributes
        # Skip zones where we cannot calculate distance
        if (
            zone_dist := distance(
                latitude,
                longitude,
                zone_attrs[EntityStateAttribute.LATITUDE],
                zone_attrs[EntityStateAttribute.LONGITUDE],
            )
        ) is None:
            continue
        zone_radius = zone_attrs[ZoneEntityStateAttribute.RADIUS]
        relation = _zone_relation(zone_dist, zone_radius, radius)
        if relation is ZoneRelation.SEPARATED or (
            containment
            and relation is ZoneRelation.OVERLAPPING
            and entity_id not in previous_in_zones
        ):
            continue

        zones.append((zone.entity_id, zone_dist, zone_radius))

        # Skip passive zones
        if zone_attrs.get(ZoneEntityStateAttribute.PASSIVE):
            continue

        # Prefer the smallest zone, using distance to its center as a tie
        # breaker. Skip this zone if it is not smaller and not equally sized but
        # closer than the current best.
        if active_zone and not (
            zone_radius < min_radius
            or (zone_radius == min_radius and zone_dist < min_dist)
        ):
            continue

        min_radius = zone_radius
        min_dist = zone_dist
        active_zone = zone

    # Sort by radius and then by distance so the smallest and closest zone is
    # first.
    zones.sort(key=lambda x: (x[2], x[1]))
    return (active_zone, [itm[0] for itm in zones])


def async_get_enclosing_zones(hass: HomeAssistant, zone_entity_id: str) -> list[str]:
    """Find zones which fully contain the given zone.

    Returns a list of zone entity_ids whose interior contains the given zone
    (``zone_dist + input_radius <= other_zone_radius``); a zone whose edge
    touches another zone's edge from the inside counts as contained. Passive
    zones are included. The queried zone itself is excluded from the result.
    The list is sorted by radius then distance, so the smallest enclosing zone
    is first.

    Returns an empty list if the zone does not exist or is unavailable.

    This method must be run in the event loop.
    """
    if (
        not (input_zone := hass.states.get(zone_entity_id))
        or input_zone.state == STATE_UNAVAILABLE
    ):
        return []
    input_attrs = input_zone.attributes
    input_latitude: float = input_attrs[EntityStateAttribute.LATITUDE]
    input_longitude: float = input_attrs[EntityStateAttribute.LONGITUDE]
    input_radius: float = input_attrs[ZoneEntityStateAttribute.RADIUS]

    zones: list[tuple[str, float, float]] = []

    # This can be called before async_setup by device tracker
    zone_entity_ids = hass.data.get(DATA_ZONE_ENTITY_IDS, ())

    for entity_id in zone_entity_ids:
        if entity_id == zone_entity_id:
            continue
        if (
            not (zone := hass.states.get(entity_id))
            # Skip unavailable zones
            or zone.state == STATE_UNAVAILABLE
        ):
            continue
        zone_attrs = zone.attributes
        if (
            zone_dist := distance(
                input_latitude,
                input_longitude,
                zone_attrs[EntityStateAttribute.LATITUDE],
                zone_attrs[EntityStateAttribute.LONGITUDE],
            )
        ) is None:
            continue
        zone_radius = zone_attrs[ZoneEntityStateAttribute.RADIUS]
        if not zone_dist + input_radius <= zone_radius:
            continue
        zones.append((zone.entity_id, zone_dist, zone_radius))

    zones.sort(key=lambda x: (x[2], x[1]))
    return [itm[0] for itm in zones]


def async_active_zone(
    hass: HomeAssistant,
    latitude: float,
    longitude: float,
    radius: float = 0,
    *,
    force_overlap: bool = False,
) -> State | None:
    """Find the active zone for given latitude, longitude.

    See async_in_zones for force_overlap.

    This method must be run in the event loop.
    """
    return async_in_zones(
        hass, latitude, longitude, radius, force_overlap=force_overlap
    )[0]


@callback
def async_setup_track_zone_entity_ids(hass: HomeAssistant) -> None:
    """Set up track of entity IDs for zones."""
    zone_entity_ids = hass.states.async_entity_ids(DOMAIN)
    hass.data[DATA_ZONE_ENTITY_IDS] = zone_entity_ids

    @callback
    def _async_add_zone_entity_id(
        event_: Event[EventStateChangedData],
    ) -> None:
        """Add zone entity ID."""
        zone_entity_ids.append(event_.data["entity_id"])
        zone_entity_ids.sort()

    @callback
    def _async_remove_zone_entity_id(
        event_: Event[EventStateChangedData],
    ) -> None:
        """Remove zone entity ID."""
        zone_entity_ids.remove(event_.data["entity_id"])

    event.async_track_state_added_domain(hass, DOMAIN, _async_add_zone_entity_id)
    event.async_track_state_removed_domain(hass, DOMAIN, _async_remove_zone_entity_id)


def in_zone(
    zone: State, latitude: float, longitude: float, radius: float | None = 0
) -> bool:
    """Test if given latitude, longitude is in given zone.

    The location is in the zone if its accuracy circle overlaps the zone.

    Async friendly.
    """
    return zone_relation(zone, latitude, longitude, radius) in (
        ZoneRelation.CONTAINED,
        ZoneRelation.OVERLAPPING,
    )


class ZoneStorageCollection(collection.DictStorageCollection):
    """Zone collection stored in storage."""

    CREATE_SCHEMA = probatio.Schema(CREATE_FIELDS)
    UPDATE_SCHEMA = probatio.Schema(UPDATE_FIELDS)

    @override
    async def _process_create_data(self, data: dict) -> dict:
        """Validate the config is valid."""
        return cast(dict, self.CREATE_SCHEMA(data))

    @callback
    @override
    def _get_suggested_id(self, info: dict) -> str:
        """Suggest an ID based on the config."""
        return cast(str, info[CONF_NAME])

    @override
    async def _update_data(self, item: dict, update_data: dict) -> dict:
        """Return a new updated data object."""
        update_data = self.UPDATE_SCHEMA(update_data)
        return {**item, **update_data}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up configured zones as well as Home Assistant zone if necessary."""
    async_setup_track_zone_entity_ids(hass)

    component = entity_component.EntityComponent[Zone](_LOGGER, DOMAIN, hass)
    id_manager = collection.IDManager()

    yaml_collection = collection.IDLessCollection(
        logging.getLogger(f"{__name__}.yaml_collection"), id_manager
    )
    collection.sync_entity_lifecycle(
        hass, DOMAIN, DOMAIN, component, yaml_collection, Zone
    )

    storage_collection = ZoneStorageCollection(
        storage.Store(hass, STORAGE_VERSION, STORAGE_KEY, owner=DOMAIN),
        id_manager,
    )
    collection.sync_entity_lifecycle(
        hass, DOMAIN, DOMAIN, component, storage_collection, Zone
    )

    if config[DOMAIN]:
        await yaml_collection.async_load(config[DOMAIN])

    await storage_collection.async_load()

    collection.DictStorageCollectionWebsocket(
        storage_collection, DOMAIN, DOMAIN, CREATE_FIELDS, UPDATE_FIELDS
    ).async_setup(hass)

    hass.data[DATA_ZONE] = ZoneData(component, storage_collection, yaml_collection)

    async_setup_services(hass)

    if component.get_entity("zone.home"):
        return True

    home_zone = Zone(_home_conf(hass))
    home_zone.entity_id = ENTITY_ID_HOME
    await component.async_add_entities([home_zone])

    async def core_config_updated(_: Event) -> None:
        """Handle core config updated."""
        await home_zone.async_update_config(_home_conf(hass))

    hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, core_config_updated)

    return True


@callback
def _home_conf(hass: HomeAssistant) -> dict:
    """Return the home zone config."""
    return {
        CONF_NAME: hass.config.location_name,
        CONF_LATITUDE: hass.config.latitude,
        CONF_LONGITUDE: hass.config.longitude,
        CONF_RADIUS: hass.config.radius,
        CONF_ICON: ICON_HOME,
        CONF_PASSIVE: False,
    }


async def async_add_imported_zone(
    hass: HomeAssistant,
    entity_id: str,
    config: ConfigType,
) -> None:
    """Add a non-editable zone imported by another integration."""
    zone = Zone.from_yaml(config)
    zone.entity_id = entity_id
    await hass.data[DATA_ZONE].component.async_add_entities([zone])


async def async_setup_entry(
    hass: HomeAssistant, config_entry: config_entries.ConfigEntry
) -> None:
    """Set up zone as config entry."""
    data = dict(config_entry.data)
    data.setdefault(CONF_PASSIVE, DEFAULT_PASSIVE)
    data.setdefault(CONF_RADIUS, DEFAULT_RADIUS)

    await hass.data[DATA_ZONE].storage_collection.async_create_item(data)

    hass.async_create_task(
        hass.config_entries.async_remove(config_entry.entry_id), eager_start=True
    )


async def async_unload_entry(
    hass: HomeAssistant, config_entry: config_entries.ConfigEntry
) -> None:
    """Will be called once we remove it."""


class Zone(collection.CollectionEntity):
    """Representation of a Zone."""

    editable: bool
    _attr_should_poll = False

    def __init__(self, config: ConfigType) -> None:
        """Initialize the zone."""
        self._config = config
        self.editable = True
        self._attrs: dict | None = None
        self._remove_listener: Callable[[], None] | None = None
        self._persons_in_zone: set[str] = set()
        self._device_trackers_in_zone: set[str] = set()
        self._set_attrs_from_config()

    def _set_attrs_from_config(self) -> None:
        """Set the attributes from the config."""
        config = self._config
        name: str = config[CONF_NAME]
        self._attr_name = name
        self._attr_unique_id = config.get(CONF_ID)
        self._attr_icon = config.get(CONF_ICON)

    @classmethod
    @override
    def from_storage(cls, config: ConfigType) -> Self:
        """Return entity instance initialized from storage."""
        zone = cls(config)
        zone.editable = True
        zone._generate_attrs()
        return zone

    @classmethod
    @override
    def from_yaml(cls, config: ConfigType) -> Self:
        """Return entity instance initialized from yaml."""
        zone = cls(config)
        zone.editable = False
        zone._generate_attrs()
        return zone

    @property
    @override
    def state(self) -> int:
        """Return the state property really does nothing for a zone."""
        return len(self._persons_in_zone)

    @override
    async def async_update_config(self, config: ConfigType) -> None:
        """Handle when the config is updated."""
        if self._config == config:
            return
        self._config = config
        self._set_attrs_from_config()
        self._generate_attrs()
        self.async_write_ha_state()

    @callback
    def _update_tracked_in_zone(
        self, tracked_in_zone: set[str], evt: Event[EventStateChangedData]
    ) -> None:
        entity_id = evt.data["entity_id"]
        cur_count = len(tracked_in_zone)
        if self._state_is_in_zone(evt.data["new_state"]):
            tracked_in_zone.add(entity_id)
        elif entity_id in tracked_in_zone:
            tracked_in_zone.remove(entity_id)

        if len(tracked_in_zone) != cur_count:
            self._generate_attrs()
            self.async_write_ha_state()

    @callback
    def _person_state_change_listener(self, evt: Event[EventStateChangedData]) -> None:
        self._update_tracked_in_zone(self._persons_in_zone, evt)

    @callback
    def _device_tracker_state_change_listener(
        self, evt: Event[EventStateChangedData]
    ) -> None:
        self._update_tracked_in_zone(self._device_trackers_in_zone, evt)

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        # Domains are hardcoded to avoid circular imports.
        person_domain = "person"
        device_tracker_domain = "device_tracker"
        self._persons_in_zone = {
            state.entity_id
            for state in self.hass.states.async_all(person_domain)
            if self._state_is_in_zone(state)
        }
        self._device_trackers_in_zone = {
            state.entity_id
            for state in self.hass.states.async_all(device_tracker_domain)
            if self._state_is_in_zone(state)
        }
        self._generate_attrs()

        self.async_on_remove(
            event.async_track_state_change_filtered(
                self.hass,
                event.TrackStates(False, set(), {person_domain}),
                self._person_state_change_listener,
            ).async_remove
        )
        self.async_on_remove(
            event.async_track_state_change_filtered(
                self.hass,
                event.TrackStates(False, set(), {device_tracker_domain}),
                self._device_tracker_state_change_listener,
            ).async_remove
        )

    @callback
    def _generate_attrs(self) -> None:
        """Generate new attrs based on config."""
        self._attr_extra_state_attributes = {
            EntityStateAttribute.LATITUDE: self._config[CONF_LATITUDE],
            EntityStateAttribute.LONGITUDE: self._config[CONF_LONGITUDE],
            ZoneEntityStateAttribute.RADIUS: self._config[CONF_RADIUS],
            ZoneEntityStateAttribute.PASSIVE: self._config[CONF_PASSIVE],
            ZoneEntityStateAttribute.PERSONS: sorted(self._persons_in_zone),
            ZoneEntityStateAttribute.DEVICE_TRACKERS: sorted(
                self._device_trackers_in_zone
            ),
            ZoneEntityStateAttribute.EDITABLE: self.editable,
        }

    @callback
    def _state_is_in_zone(self, state: State | None) -> bool:
        """Return if given state is in zone."""

        from homeassistant.components.device_tracker import (  # noqa: PLC0415
            DeviceTrackerEntityStateAttribute,
        )

        return (
            state is not None
            and DeviceTrackerEntityStateAttribute.IN_ZONES in state.attributes
            and self.entity_id
            in state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES]
        )


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
