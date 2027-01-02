"""Constants for the Fuelprices.dk integration."""

DOMAIN = "fuelprices_dk"

CONF_COMPANY = "company"
CONF_STATION = "station"
CONF_STATION_CATEGORY = "station_category"

CATEGORY_FUEL = "fuel"
CATEGORY_CHARGING = "charging"

SUBENTRY_TYPE_STATION = "station"
SUBENTRY_TYPE_CHARGING_STATION = "charging_station"
STATION_SUBENTRY_TYPES = {SUBENTRY_TYPE_STATION, SUBENTRY_TYPE_CHARGING_STATION}

WEBSITE_URL = "https://fuelprices.dk"
