"""Home Assistant integration constants."""

from tcl_iot_cloud.const import (  # noqa: F401
    DOMESTIC_APP_SECRET,
    TOKEN_REFRESH_WINDOW_MS,
)

DOMAIN = "tcl_smart_home"
NAME = "TCL Smart Home"

PLATFORMS = [
    "binary_sensor",
    "button",
    "climate",
    "number",
    "select",
    "sensor",
    "switch",
]

CONF_COUNTRY_CODE = "country_code"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_TOKEN_EXPIRES = "token_expires"
CONF_VERIFY_SSL = "verify_ssl"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_SCAN_INTERVAL_SECONDS = 30
MIN_SCAN_INTERVAL_SECONDS = 15
MAX_SCAN_INTERVAL_SECONDS = 300
QR_VALIDITY_SECONDS = 300
MODEL_REFRESH_INTERVAL_SECONDS = 900
LOCK_TYPE_REFRESH_INTERVAL_SECONDS = 86_400

ATTR_DEVICE_ID = "device_id"
ATTR_PROPERTY = "property"
ATTR_VALUE = "value"

SERVICE_SET_PROPERTY = "set_property"
