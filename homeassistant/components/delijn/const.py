"""Constants for the De Lijn integration."""

import logging
from typing import Final

DOMAIN: Final = "delijn"

LOGGER = logging.getLogger(__package__)

INTEGRATION_TITLE: Final = "De Lijn"

CONF_NEXT_DEPARTURE: Final = "next_departure"
CONF_NUMBER_OF_DEPARTURES: Final = "number_of_departures"
CONF_STOP_ID: Final = "stop_id"
CONF_STOP_NUMBER: Final = "stop_number"

DEFAULT_NUMBER_OF_DEPARTURES: Final = 5

SUBENTRY_TYPE_STOP: Final = "stop"
