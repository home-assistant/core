"""Support for Keba notifications."""

from typing import Any, override

from homeassistant.components.notify import (
    BaseNotificationService,
    NotifyServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import DOMAIN


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> KebaNotificationService:
    """Return the notify service."""

    client = hass.data[DOMAIN]
    return KebaNotificationService(client)


class KebaNotificationService(BaseNotificationService):
    """Notification service for KEBA EV Chargers."""

    def __init__(self, client):
        """Initialize the service."""
        self._client = client

    @override
    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send the message."""
        text = message.replace(" ", "$")  # Will be translated back by the display

        data = kwargs[NotifyServiceArgument.DATA] or {}
        min_time = float(data.get("min_time", 2))
        max_time = float(data.get("max_time", 10))

        await self._client.set_text(text, min_time, max_time)
