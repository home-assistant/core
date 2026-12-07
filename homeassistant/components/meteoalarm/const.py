"""Constants for the MeteoAlarm integration."""

from homeassistant.const import Platform

DOMAIN = "meteoalarm"

PLATFORMS = [Platform.BINARY_SENSOR]

CONF_PROVINCE = "province"
# The EMMA_ID areas containing a location's point, from async_update_geocodes()
CONF_GEOCODES = "geocodes"
# Set once the region name has matched a whole area name or a code
CONF_PROVINCE_CONFIRMED = "province_confirmed"
# Partial names replaced through the repair, so the YAML import skips them
CONF_PREVIOUS_PROVINCES = "previous_provinces"

ISSUE_PARTIAL_PROVINCE = "partial_province"
# From this version, a region name only matches a whole area name or a code
PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION = "2027.7.0"
# Joins the areas in the issue data; feeds split area names on it
AREA_SEPARATOR = "|"

DEFAULT_LANGUAGE = "en"
DEFAULT_NAME = "meteoalarm"

ATTRIBUTION = "Information provided by MeteoAlarm"

# MeteoAlarm's countries, from their ISO 3166 code to the name in the feed URL
# (https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-<country>)
COUNTRIES = {
    "AD": "andorra",
    "AT": "austria",
    "BA": "bosnia-herzegovina",
    "BE": "belgium",
    "BG": "bulgaria",
    "CH": "switzerland",
    "CY": "cyprus",
    "CZ": "czechia",
    "DE": "germany",
    "DK": "denmark",
    "EE": "estonia",
    "ES": "spain",
    "FI": "finland",
    "FR": "france",
    "GB": "united-kingdom",
    "GR": "greece",
    "HR": "croatia",
    "HU": "hungary",
    "IE": "ireland",
    "IL": "israel",
    "IS": "iceland",
    "IT": "italy",
    "LT": "lithuania",
    "LU": "luxembourg",
    "LV": "latvia",
    "MD": "moldova",
    "ME": "montenegro",
    "MK": "republic-of-north-macedonia",
    "MT": "malta",
    "NL": "netherlands",
    "NO": "norway",
    "PL": "poland",
    "PT": "portugal",
    "RO": "romania",
    "RS": "serbia",
    "SE": "sweden",
    "SI": "slovenia",
    "SK": "slovakia",
    "UA": "ukraine",
}
