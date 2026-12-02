"""Home Assistant integration constants."""

from homeassistant.const import Platform

from tcl_iot_cloud.const import DOMESTIC_APP_SECRET as DOMESTIC_APP_SECRET
from tcl_iot_cloud.const import (  # noqa: F401
    TOKEN_REFRESH_WINDOW_MS,
)

DOMAIN = "tcl_smart_home"
NAME = "TCL Smart Home"

PLATFORMS = [Platform.CLIMATE]

CONF_COUNTRY_CODE = "country_code"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_TOKEN_EXPIRES = "token_expires"
CONF_VERIFY_SSL = "verify_ssl"

DEFAULT_SCAN_INTERVAL_SECONDS = 30
QR_VALIDITY_SECONDS = 300
MODEL_REFRESH_INTERVAL_SECONDS = 900
LOCK_TYPE_REFRESH_INTERVAL_SECONDS = 86_400

__all__ = [
    "CONF_ACCESS_TOKEN",
    "CONF_COUNTRY_CODE",
    "CONF_REFRESH_TOKEN",
    "CONF_TOKEN_EXPIRES",
    "CONF_VERIFY_SSL",
    "DEFAULT_SCAN_INTERVAL_SECONDS",
    "DOMAIN",
    "DOMESTIC_APP_SECRET",
    "LOCK_TYPE_REFRESH_INTERVAL_SECONDS",
    "MODEL_REFRESH_INTERVAL_SECONDS",
    "NAME",
    "PLATFORMS",
    "QR_VALIDITY_SECONDS",
    "TOKEN_REFRESH_WINDOW_MS",
]
