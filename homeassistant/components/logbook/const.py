"""Event parser and human readable log generator."""

from typing import Any

from homeassistant.components.automation import EVENT_AUTOMATION_TRIGGERED
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityStateAttribute,
)
from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.components.script import EVENT_SCRIPT_STARTED
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_LOGBOOK_ENTRY
from homeassistant.util.event_type import EventType

#
# Domains that are always continuous
#
# These are hard coded here to avoid importing
# the entire counter, image, and proximity integrations
# to get the name of the domain.
ALWAYS_CONTINUOUS_DOMAINS = {"counter", "image", "proximity"}

# Domains that are continuous if there is a UOM set on the entity
CONDITIONALLY_CONTINUOUS_DOMAINS = {SENSOR_DOMAIN}

DOMAIN = "logbook"

CONTEXT_USER_ID = "context_user_id"
CONTEXT_ENTITY_ID = "context_entity_id"
CONTEXT_ENTITY_ID_NAME = "context_entity_id_name"
CONTEXT_EVENT_TYPE = "context_event_type"
CONTEXT_DOMAIN = "context_domain"
CONTEXT_STATE = "context_state"
CONTEXT_SOURCE = "context_source"
CONTEXT_SERVICE = "context_service"
CONTEXT_NAME = "context_name"
CONTEXT_MESSAGE = "context_message"

LOGBOOK_ENTRY_CONTEXT_ID = "context_id"
LOGBOOK_ENTRY_DOMAIN = "domain"
LOGBOOK_ENTRY_ENTITY_ID = "entity_id"
LOGBOOK_ENTRY_ICON = "icon"
LOGBOOK_ENTRY_ITEM_ID = "item_id"
LOGBOOK_ENTRY_RUN_ID = "run_id"
LOGBOOK_ENTRY_SOURCE = "source"
LOGBOOK_ENTRY_MESSAGE = "message"
LOGBOOK_ENTRY_NAME = "name"
LOGBOOK_ENTRY_SERVICE = "service"
LOGBOOK_ENTRY_SERVICE_DATA = "service_data"
LOGBOOK_ENTRY_STATE = "state"
LOGBOOK_ENTRY_ATTRIBUTES = "attributes"
LOGBOOK_ENTRY_ATTRIBUTE_CHANGES = "attribute_changes"
LOGBOOK_ENTRY_WHEN = "when"

# State attributes surfaced in logbook entries; extend as needed.
EXPOSED_STATE_ATTRIBUTES = {EventEntityStateAttribute.EVENT_TYPE}

# Attributes, by domain, whose changes are logged even if the state is the same.
# Only list recorded attributes, or the history misses what the live stream shows.
LOGGED_ATTRIBUTE_CHANGES: dict[str, tuple[str, ...]] = {
    CLIMATE_DOMAIN: (
        ClimateEntityStateAttribute.TARGET_TEMPERATURE,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW,
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH,
    ),
}

# Automation events that can affect an entity_id or device_id
AUTOMATION_EVENTS = {EVENT_AUTOMATION_TRIGGERED, EVENT_SCRIPT_STARTED}

# Events that are built-in to the logbook or core
BUILT_IN_EVENTS: set[EventType[Any] | str] = {EVENT_LOGBOOK_ENTRY, EVENT_CALL_SERVICE}
