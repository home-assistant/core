"""Describe transitions recovered from Schlage lock history."""

from collections.abc import Callable

from homeassistant.components.logbook import (
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_NAME,
    LOGBOOK_ENTRY_STATE,
    LazyEventPartialState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.event_type import EventType

from .const import DOMAIN, EVENT_LOCK_ACTIVITY, SchlageLockActivityEvent


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[
        [
            str,
            EventType[SchlageLockActivityEvent],
            Callable[[LazyEventPartialState], dict[str, str]],
        ],
        None,
    ],
) -> None:
    """Register recovered transitions as activity for the lock entity."""

    @callback
    def describe_lock_activity(event: LazyEventPartialState) -> dict[str, str]:
        return {
            LOGBOOK_ENTRY_ENTITY_ID: event.data["entity_id"],
            LOGBOOK_ENTRY_NAME: event.data["name"],
            LOGBOOK_ENTRY_STATE: event.data["event_type"],
        }

    async_describe_event(DOMAIN, EVENT_LOCK_ACTIVITY, describe_lock_activity)
