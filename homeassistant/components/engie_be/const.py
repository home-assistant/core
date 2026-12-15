"""Constants for the ENGIE Belgium integration."""

from datetime import timedelta
import logging
from zoneinfo import ZoneInfo

DOMAIN = "engie_be"
ATTRIBUTION = "Data provided by ENGIE Belgium"

LOGGER = logging.getLogger(__package__)

CONF_MFA_METHOD = "mfa_method"
CONF_REFRESH_TOKEN = "refresh_token"

USER_MANAGEMENT_URL = (
    "https://www.engie.be/nl/energiedesk/usermanagement/manage-access/"
)

BRUSSELS_TIME_ZONE = ZoneInfo("Europe/Brussels")

CONTRACTS_RETRY_INTERVAL = timedelta(minutes=5)

RELATIONS_SCAN_INTERVAL = timedelta(hours=1)
PRICES_SCAN_INTERVAL = timedelta(hours=1)
EPEX_SCAN_INTERVAL = timedelta(hours=1)
PEAKS_SCAN_INTERVAL = timedelta(hours=1)

VEHICLES_SCAN_INTERVAL = timedelta(minutes=15)
MAX_DEPARTURE_AHEAD = timedelta(days=7)
VEHICLE_DEVICE_PREFIX = "vehicle_"
