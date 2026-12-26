"""Tests for the Supervisor integration."""

from homeassistant.components.hassio.const import EVENT_SUPERVISOR_EVENT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

SUPERVISOR_TOKEN = "123456"


def supervisor_started(hass: HomeAssistant) -> None:
    """Send the Supervisor startup event."""
    async_dispatcher_send(
        hass,
        EVENT_SUPERVISOR_EVENT,
        {
            "event": "supervisor_update",
            "update_key": "supervisor",
            "data": {"startup": "complete"},
        },
    )
