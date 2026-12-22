"""Constants for the Open Hardware Monitor integration."""

from homeassistant.const import Platform

DOMAIN = "openhardwaremonitor"
INTEGRATION_TITLE = "Open Hardware Monitor"
DEFAULT_PORT = 8085
REQUEST_TIMEOUT = 30.0
PLATFORMS = [Platform.SENSOR]
