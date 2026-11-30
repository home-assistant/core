"""Constants for the SolarEdge Monitoring API."""

from datetime import timedelta
import logging
from typing import Final

DOMAIN = "solaredge"

LOGGER = logging.getLogger(__package__)

DATA_MODULES_COORDINATOR: Final = "modules_coordinator"

# Config for solaredge monitoring api requests.
CONF_SITE_ID = "site_id"
CONF_SECTION_WEB_AUTH = "web_auth"
DEFAULT_NAME = "SolarEdge"

MODULE_STATISTICS_UPDATE_DELAY = timedelta(hours=12)
