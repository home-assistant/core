"""Support for Netgear LTE notifications."""

from typing import Any, override

import eternalegypt
from eternalegypt.eternalegypt import Modem

from homeassistant.components.notify import (
    BaseNotificationService,
    NotifyServiceArgument,
)
from homeassistant.const import CONF_RECIPIENT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import CONF_NOTIFY, DOMAIN, LOGGER


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> NetgearNotifyService | None:
    """Get the notification service."""
    if discovery_info is None:
        return None

    return NetgearNotifyService(config, discovery_info)


class NetgearNotifyService(BaseNotificationService):
    """Implementation of a notification service."""

    def __init__(
        self,
        config: ConfigType,
        discovery_info: dict[str, Any],
    ) -> None:
        """Initialize the service."""
        self.config = config
        self.modem: Modem = discovery_info["modem"]
        discovery_info["entry"].async_on_unload(self.async_unregister_services)

    @override
    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send a message to a user."""

        if not self.modem.token:
            LOGGER.error("Modem not ready")
            return
        if not (targets := kwargs.get(NotifyServiceArgument.TARGET)):
            targets = self.config[CONF_NOTIFY][CONF_RECIPIENT]
        if not targets:
            LOGGER.warning("No recipients")
            return

        if not message:
            return

        for target in targets:
            try:
                await self.modem.sms(target, message)
            except eternalegypt.Error as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="send_message_failed",
                    translation_placeholders={"target": target},
                ) from err
