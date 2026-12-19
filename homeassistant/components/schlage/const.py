"""Constants for the Schlage integration."""

from datetime import timedelta
import logging
from typing import TypedDict

from homeassistant.util.event_type import EventType

DOMAIN = "schlage"
LOGGER = logging.getLogger(__package__)
MANUFACTURER = "Schlage"
UPDATE_INTERVAL = timedelta(seconds=30)


class SchlageLockActivityEvent(TypedDict):
    """A transition recovered from Schlage lock history."""

    device_id: str | None
    entity_id: str
    event_type: str
    name: str
    occurred_at: str
    source: str


EVENT_LOCK_ACTIVITY: EventType[SchlageLockActivityEvent] = EventType(
    "schlage_lock_activity"
)
