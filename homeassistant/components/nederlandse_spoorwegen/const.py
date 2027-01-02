"""Constants for the Nederlandse Spoorwegen integration."""

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "nederlandse_spoorwegen"
INTEGRATION_TITLE = "Nederlandse Spoorwegen"
SUBENTRY_TYPE_ROUTE = "route"
ROUTE_MODEL = "Route"
# Europe/Amsterdam timezone for Dutch rail API expectations
AMS_TZ = ZoneInfo("Europe/Amsterdam")
# Update every 2 minutes
SCAN_INTERVAL = timedelta(minutes=2)

CONF_FROM = "from"
CONF_TO = "to"
CONF_VIA = "via"
CONF_TIME = "time"
