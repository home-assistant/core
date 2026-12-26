"""Describe logbook events."""

from collections.abc import Callable
from typing import Any

from homeassistant.components.logbook import (
    LOGBOOK_ENTRY_ICON,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
    LazyEventPartialState,
)
from homeassistant.core import HomeAssistant, callback

from .auth import EVENT_USER_IMPERSONATED, EVENT_USER_IMPERSONATION_ENDED
from .const import DOMAIN


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[
        [str, str, Callable[[LazyEventPartialState], dict[str, Any]]], None
    ],
) -> None:
    """Describe logbook events."""

    @callback
    def async_describe_impersonation(event: LazyEventPartialState) -> dict[str, Any]:
        """Describe an impersonation event."""
        action = "started" if event.event_type == EVENT_USER_IMPERSONATED else "stopped"
        return {
            LOGBOOK_ENTRY_NAME: event.data["impersonator_name"],
            LOGBOOK_ENTRY_MESSAGE: f"{action} viewing as {event.data['user_name']}",
            LOGBOOK_ENTRY_ICON: "mdi:account-eye",
        }

    async_describe_event(DOMAIN, EVENT_USER_IMPERSONATED, async_describe_impersonation)
    async_describe_event(
        DOMAIN, EVENT_USER_IMPERSONATION_ENDED, async_describe_impersonation
    )
