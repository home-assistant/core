"""Constants for the AVM FRITZ!SmartHome integration."""

import logging
from typing import Final

from homeassistant.const import Platform

COLOR_MODE: Final = "1"
COLOR_TEMP_MODE: Final = "4"

DEFAULT_URL: Final = "http://fritz.box"
DEFAULT_USERNAME: Final = "admin"
DEFAULT_VERIFY_SSL: Final = True

DOMAIN: Final = "fritzbox"

LOGGER: Final[logging.Logger] = logging.getLogger(__package__)

PLATFORMS: Final[list[Platform]] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]
