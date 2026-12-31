"""Event parser and human readable log generator."""

from collections.abc import Callable, Collection, Mapping
from typing import Any

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    NON_NUMERIC_DEVICE_CLASSES,
    SensorEntityCapabilityAttribute,
)
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_LOGBOOK_ENTRY,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    is_callback,
    split_entity_id,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.event_type import EventType

from .const import (
    ALWAYS_CONTINUOUS_DOMAINS,
    AUTOMATION_EVENTS,
    BUILT_IN_EVENTS,
    DOMAIN,
    LOGBOOK_ENTRY_DOMAIN,
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
    LOGGED_ATTRIBUTE_CHANGES,
)
from .models import LogbookConfig

_EVENT_DATA_DEVICE_ID = "device_id"
_EVENT_DATA_DOMAIN = "domain"
_EVENT_DATA_ENTITY_ID = "entity_id"


def async_filter_entities(hass: HomeAssistant, entity_ids: list[str]) -> list[str]:
    """Filter out any entities that logbook will not produce results for."""
    ent_reg = er.async_get(hass)
    return [
        entity_id
        for entity_id in entity_ids
        if (domain := split_entity_id(entity_id)[0]) not in ALWAYS_CONTINUOUS_DOMAINS
        and not (
            domain == SENSOR_DOMAIN and is_sensor_continuous(hass, ent_reg, entity_id)
        )
    ]


@callback
def _async_config_entries_for_ids(
    hass: HomeAssistant, entity_ids: list[str] | None, device_ids: list[str] | None
) -> set[str]:
    """Find the config entry ids for a set of entities or devices."""
    config_entry_ids: set[str] = set()
    if entity_ids:
        eng_reg = er.async_get(hass)
        for entity_id in entity_ids:
            if (entry := eng_reg.async_get(entity_id)) and entry.config_entry_id:
                config_entry_ids.add(entry.config_entry_id)
    if device_ids:
        dev_reg = dr.async_get(hass)
        for device_id in device_ids:
            if not (device := dev_reg.async_get(device_id)):
                continue
            if device.is_composite_device:
                config_entry_ids |= device.config_entries
            else:
                config_entry_ids.add(device.config_entry_id)
    return config_entry_ids


def async_determine_event_types(
    hass: HomeAssistant, entity_ids: list[str] | None, device_ids: list[str] | None
) -> set[EventType[Any] | str]:
    """Reduce the event types based on the entity ids and device ids."""
    logbook_config: LogbookConfig = hass.data[DOMAIN]
    external_events = logbook_config.external_events
    if not entity_ids and not device_ids:
        return {*BUILT_IN_EVENTS, *external_events}

    interested_domains: set[str] = set()
    for entry_id in _async_config_entries_for_ids(hass, entity_ids, device_ids):
        if entry := hass.config_entries.async_get_entry(entry_id):
            interested_domains.add(entry.domain)

    #
    # automations and scripts can refer to entities or devices
    # but they do not have a config entry so we need
    # to add them since we have historically included
    # them when matching only on entities
    #
    interested_event_types: set[EventType[Any] | str] = {
        external_event
        for external_event, domain_call in external_events.items()
        if domain_call[0] in interested_domains
    } | AUTOMATION_EVENTS
    if entity_ids:
        # We also allow entity_ids to be recorded via manual logbook entries.
        interested_event_types.add(EVENT_LOGBOOK_ENTRY)

    return interested_event_types


@callback
def extract_attr(
    event_type: EventType[Any] | str, source: Mapping[str, Any], attr: str
) -> list[str]:
    """Extract an attribute as a list or string.

    For EVENT_CALL_SERVICE events, the entity_id is inside service_data,
    not at the top level. Check service_data as a fallback.
    """
    if (value := source.get(attr)) is None:
        # Early return to avoid unnecessary dict lookups for non-service events
        if event_type != EVENT_CALL_SERVICE:
            return []
        if service_data := source.get("service_data"):
            value = service_data.get(attr)
        if value is None:
            return []
    if isinstance(value, list):
        return value
    return str(value).split(",")


@callback
def event_forwarder_filtered(
    target: Callable[[Event], None],
    entities_filter: Callable[[str], bool] | None,
    entity_ids: list[str] | None,
    device_ids: list[str] | None,
) -> Callable[[Event], None]:
    """Make a callable to filter events."""
    if not entities_filter and not entity_ids and not device_ids:
        # No filter
        # - Script Trace (context ids)
        # - Automation Trace (context ids)
        return target

    if entities_filter:
        # We have an entity filter:
        # - Logbook panel

        @callback
        def _forward_events_filtered_by_entities_filter(event: Event) -> None:
            assert entities_filter is not None
            event_data = event.data
            entity_ids = extract_attr(
                event.event_type, event_data, _EVENT_DATA_ENTITY_ID
            )
            if entity_ids and not any(
                entities_filter(entity_id) for entity_id in entity_ids
            ):
                return
            domain = event_data.get(_EVENT_DATA_DOMAIN)
            if domain and not entities_filter(f"{domain}._"):
                return
            target(event)

        return _forward_events_filtered_by_entities_filter

    # We are filtering on entity_ids and/or device_ids:
    # - Areas
    # - Devices
    # - Logbook Card
    entity_ids_set = set(entity_ids) if entity_ids else set()
    device_ids_set = set(device_ids) if device_ids else set()

    @callback
    def _forward_events_filtered_by_device_entity_ids(event: Event) -> None:
        event_data = event.data
        event_type = event.event_type
        if entity_ids_set.intersection(
            extract_attr(event_type, event_data, _EVENT_DATA_ENTITY_ID)
        ) or device_ids_set.intersection(
            extract_attr(event_type, event_data, _EVENT_DATA_DEVICE_ID)
        ):
            target(event)

    return _forward_events_filtered_by_device_entity_ids


@callback
def async_subscribe_events(
    hass: HomeAssistant,
    subscriptions: list[CALLBACK_TYPE],
    target: Callable[[Event[Any]], None],
    event_types: Collection[EventType[Any] | str],
    entities_filter: Callable[[str], bool] | None,
    entity_ids: list[str] | None,
    device_ids: list[str] | None,
) -> None:
    """Subscribe to events for the entities and devices or all.

    These are the events we need to listen for to do
    the live logbook stream.
    """
    assert is_callback(target), "target must be a callback"
    event_forwarder = event_forwarder_filtered(
        target, entities_filter, entity_ids, device_ids
    )
    subscriptions.extend(
        hass.bus.async_listen(event_type, event_forwarder) for event_type in event_types
    )

    if device_ids and not entity_ids:
        # No entities to subscribe to but we are filtering
        # on device ids so we do not want to get any state
        # changed events
        return

    @callback
    def _forward_state_events_filtered(event: Event[EventStateChangedData]) -> None:
        if (old_state := event.data["old_state"]) is None or (
            new_state := event.data["new_state"]
        ) is None:
            return
        if _is_state_filtered(new_state, old_state) or (
            entities_filter and not entities_filter(new_state.entity_id)
        ):
            return
        target(event)

    if entity_ids:
        subscriptions.append(
            async_track_state_change_event(
                hass, entity_ids, _forward_state_events_filtered
            )
        )
        return

    # We want the firehose
    subscriptions.append(
        hass.bus.async_listen(
            EVENT_STATE_CHANGED,
            _forward_state_events_filtered,
        )
    )


def _device_class_is_numeric(device_class: str | None) -> bool:
    return device_class is not None and device_class not in NON_NUMERIC_DEVICE_CLASSES


def is_sensor_continuous(
    hass: HomeAssistant, ent_reg: er.EntityRegistry, entity_id: str
) -> bool:
    """Determine if a sensor is continuous.

    Sensors with a unit_of_measurement or state_class are considered continuous.

    The unit_of_measurement check will already happen if this is
    called for historical data because the SQL query generated by _get_events
    will filter out any sensors with a unit_of_measurement.

    If the state still exists in the state machine, this function still
    checks for EntityStateAttribute.UNIT_OF_MEASUREMENT since the live mode is not filtered
    by the SQL query.
    """
    # If it is in the state machine we can quick check if it
    # has a unit_of_measurement or state_class, and filter if
    # it does
    if (state := hass.states.get(entity_id)) and (attributes := state.attributes):
        return (
            EntityStateAttribute.UNIT_OF_MEASUREMENT in attributes
            or SensorEntityCapabilityAttribute.STATE_CLASS in attributes
            or _device_class_is_numeric(
                attributes.get(EntityStateAttribute.DEVICE_CLASS)
            )
        )
    # If its not in the state machine, we need to check
    # the entity registry to see if its a sensor
    # filter with a state class. We do not check
    # for unit_of_measurement since the SQL query
    # will filter out any sensors with a unit_of_measurement
    # and we should never get here in live mode because
    # the state machine will always have the state.
    return bool(
        (entry := ent_reg.async_get(entity_id))
        and (
            (
                entry.capabilities
                and entry.capabilities.get(SensorEntityCapabilityAttribute.STATE_CLASS)
            )
            or _device_class_is_numeric(entry.device_class)
        )
    )


def get_attribute_changes(
    domain: str,
    old_state: str | None,
    old_attributes: Mapping[str, Any],
    new_state: str | None,
    new_attributes: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Return the new value, and the old one if any, of each changed logged attribute.

    An attribute without an old value only counts if the state changed too, or if
    it replaces another one, like a target range that replaces a single target.
    Otherwise it only became available.
    """
    names = LOGGED_ATTRIBUTE_CHANGES.get(domain, ())
    include_added = (
        old_state != new_state
        and old_state not in (None, STATE_UNAVAILABLE, STATE_UNKNOWN)
    ) or any(
        old_attributes.get(name) is not None and new_attributes.get(name) is None
        for name in names
    )
    changes: dict[str, dict[str, Any]] = {}
    for name in names:
        old = old_attributes.get(name)
        new = new_attributes.get(name)
        if new is None or old == new:
            continue
        if old is not None:
            changes[name] = {"old": old, "new": new}
        elif include_added:
            changes[name] = {"new": new}
    return changes


def _is_state_filtered(new_state: State, old_state: State) -> bool:
    """Check if the logbook should filter a state.

    Used when we are in live mode to ensure
    we only get significant changes (state.last_changed != state.last_updated)
    or changes of a logged attribute.
    """
    return bool(
        (
            (
                new_state.state == old_state.state
                or new_state.last_changed != new_state.last_updated
            )
            and not get_attribute_changes(
                new_state.domain,
                old_state.state,
                old_state.attributes,
                new_state.state,
                new_state.attributes,
            )
        )
        or new_state.domain in ALWAYS_CONTINUOUS_DOMAINS
        or (
            new_state.domain == SENSOR_DOMAIN
            and (
                EntityStateAttribute.UNIT_OF_MEASUREMENT in new_state.attributes
                or SensorEntityCapabilityAttribute.STATE_CLASS in new_state.attributes
                or _device_class_is_numeric(
                    new_state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
                )
            )
        )
    )


def log_entry(
    hass: HomeAssistant,
    name: str,
    message: str,
    domain: str | None = None,
    entity_id: str | None = None,
    context: Context | None = None,
) -> None:
    """Add an entry to the logbook."""
    hass.add_job(async_log_entry, hass, name, message, domain, entity_id, context)


@callback
def async_log_entry(
    hass: HomeAssistant,
    name: str,
    message: str,
    domain: str | None = None,
    entity_id: str | None = None,
    context: Context | None = None,
) -> None:
    """Add an entry to the logbook."""
    data = {LOGBOOK_ENTRY_NAME: name, LOGBOOK_ENTRY_MESSAGE: message}

    if domain is not None:
        data[LOGBOOK_ENTRY_DOMAIN] = domain
    if entity_id is not None:
        data[LOGBOOK_ENTRY_ENTITY_ID] = entity_id
    hass.bus.async_fire(EVENT_LOGBOOK_ENTRY, data, context=context)
