"""Twilio Call platform for notify component."""

import logging
from typing import Any, override
import urllib

import probatio
from twilio.base.exceptions import TwilioRestException

from homeassistant.components.notify import (
    PLATFORM_SCHEMA as NOTIFY_PLATFORM_SCHEMA,
    BaseNotificationService,
    NotifyServiceArgument,
)
from homeassistant.components.twilio import get_client
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

_LOGGER = logging.getLogger(__name__)

DOMAIN = "twilio_call"

CONF_FROM_NUMBER = "from_number"


def _restore_yaml_plus(value: Any) -> Any:
    """Restore the plus YAML drops when it reads an unquoted +<digits> as an int."""
    if isinstance(value, int) and not isinstance(value, bool):
        return f"+{value}"
    return value


PLATFORM_SCHEMA = NOTIFY_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_FROM_NUMBER): probatio.All(
            _restore_yaml_plus, cv.string, probatio.E164(normalize=False)
        )
    }
)


def get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> TwilioCallNotificationService:
    """Get the Twilio Call notification service."""
    return TwilioCallNotificationService(get_client(hass), config[CONF_FROM_NUMBER])


class TwilioCallNotificationService(BaseNotificationService):
    """Implement the notification service for the Twilio Call service."""

    def __init__(self, twilio_client, from_number):
        """Initialize the service."""
        self.client = twilio_client
        self.from_number = from_number

    @override
    def send_message(self, message: str = "", **kwargs: Any) -> None:
        """Call to specified target users."""
        if not (targets := kwargs.get(NotifyServiceArgument.TARGET)):
            _LOGGER.warning("At least 1 target is required")
            return

        if message.startswith(("http://", "https://")):
            twimlet_url = message
        else:
            twimlet_url = "http://twimlets.com/message?Message="
            twimlet_url += urllib.parse.quote(message, safe="")

        failed_targets: list[str] = []
        for target in targets:
            try:
                self.client.calls.create(
                    to=target, url=twimlet_url, from_=self.from_number
                )
            except TwilioRestException as err:
                _LOGGER.debug("Failed to call %s: %s", target, err)
                failed_targets.append(target)

        if failed_targets:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="call_failed",
                translation_placeholders={"targets": ", ".join(failed_targets)},
            )
