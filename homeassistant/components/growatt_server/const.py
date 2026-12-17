"""Define constants for the Growatt Server integration."""

from datetime import timedelta

from homeassistant.const import Platform

DEVICE_SCAN_INTERVAL = timedelta(hours=1)

# A 507 can mean a lockout of up to 24 hours, which frequent logins may extend.
# Growatt doesn't say when it ends, so hourly retries limit logins but still recover.
RATE_LIMIT_RETRY_AFTER = timedelta(hours=1)

CONF_PLANT_ID = "plant_id"

# Auth types for config flow
AUTH_PASSWORD = "password"
AUTH_API_TOKEN = "api_token"
CONF_AUTH_TYPE = "auth_type"
DEFAULT_AUTH_TYPE = AUTH_PASSWORD

DEFAULT_PLANT_ID = "0"

DEFAULT_NAME = "Growatt"

SERVER_URLS_NAMES = {
    "north_america": "https://openapi-us.growatt.com/",
    "australia_new_zealand": "https://openapi-au.growatt.com/",
    "china": "https://openapi-cn.growatt.com/",
    "other_regions": "https://openapi.growatt.com/",
    "smten_server": "http://server.smten.com/",
    "era_server": "http://ess-server.atesspower.com/",
}

DEPRECATED_URLS = [
    "https://server.growatt.com/",
    "https://server-api.growatt.com/",
    "https://server-us.growatt.com/",
]

DEFAULT_URL = "other_regions"

DOMAIN = "growatt_server"

PLATFORMS = [Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]

# Growatt Classic API error codes
LOGIN_INVALID_AUTH_CODE = "502"


# Config flow error types (also used as abort reasons)
ERROR_CANNOT_CONNECT = "cannot_connect"  # Used for both form errors and aborts
ERROR_INVALID_AUTH = "invalid_auth"

# Config flow abort reasons
ABORT_NO_PLANTS = "no_plants"

# Battery modes for TOU (Time of Use) settings
BATT_MODE_LOAD_FIRST = 0
BATT_MODE_BATTERY_FIRST = 1
BATT_MODE_GRID_FIRST = 2

# Supported device types for coordinator creation
SUPPORTED_DEVICE_TYPES = ["inverter", "tlx", "storage", "mix", "min", "sph", "max"]

# Maps V1 API device type integers to coordinator device-type strings.
# Type 4 (MAX) uses the MAX endpoints: hardware testing showed the MIN/TLX
# endpoints do not return data for these devices, while max_last_data does.
# The same device can be reported as both type 1 and type 4, so only type 4
# is mapped to keep a single coordinator per device serial number.
V1_DEVICE_TYPES: dict[int, str] = {4: "max", 5: "sph", 7: "min"}
