"""Support for Keba notifications."""

from typing import Any, override

from homeassistant.components.notify import (
    BaseNotificationService,
    NotifyServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import KebaConfigEntry
from .const import DOMAIN


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> KebaNotificationService:
    """Return the notify service."""
    return KebaNotificationService()


class KebaNotificationService(BaseNotificationService):
    """Notification service for KEBA EV Chargers.

    It is set up once, from the config entry or from a YAML notify platform,
    and sends to the charging station that is loaded at that moment.
    """

    @override
    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send the message."""
        entries: list[KebaConfigEntry] = self.hass.config_entries.async_loaded_entries(
            DOMAIN
        )
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_loaded"
            )

        text = message.replace(" ", "$")  # Will be translated back by the display

        data = kwargs[NotifyServiceArgument.DATA] or {}
        min_time = float(data.get("min_time", 2))
        max_time = float(data.get("max_time", 10))

        await entries[0].runtime_data.set_text(text, min_time, max_time)
