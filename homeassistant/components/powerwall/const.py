"""Constants for the Tesla Powerwall integration."""

from typing import Final

DOMAIN = "powerwall"

POWERWALL_BASE_INFO: Final = "base_info"
POWERWALL_COORDINATOR: Final = "coordinator"
POWERWALL_API: Final = "api_instance"
POWERWALL_API_CHANGED: Final = "api_changed"

UPDATE_INTERVAL = 30

MODEL = "PowerWall 2"
MANUFACTURER = "Tesla"

CONFIG_ENTRY_COOKIE = "cookie"
AUTH_COOKIE_KEY = "AuthCookie"
