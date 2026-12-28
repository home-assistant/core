"""Constants for the Alert integration."""

from enum import StrEnum
import logging
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .entity import AlertEntity

DOMAIN: Final = "alert"

DATA_COMPONENT: HassKey[EntityComponent[AlertEntity]] = HassKey(DOMAIN)

LOGGER = logging.getLogger(__package__)

BREAKS_IN_HA_VERSION = "2027.7.0"
DOCS_URL = "https://www.home-assistant.io/integrations/alert/#replacing-an-alert-with-an-automation"

CONF_CAN_ACK = "can_acknowledge"
CONF_NOTIFIERS = "notifiers"
CONF_SKIP_FIRST = "skip_first"
CONF_ALERT_MESSAGE = "message"
CONF_DONE_MESSAGE = "done_message"
CONF_TITLE = "title"
CONF_DATA = "data"

DEFAULT_CAN_ACK = True
DEFAULT_SKIP_FIRST = False


class AlertService(StrEnum):
    """Store keys for Alert services."""

    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"
