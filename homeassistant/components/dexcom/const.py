"""Constants for the Dexcom integration."""

from homeassistant.const import Platform

DOMAIN = "dexcom"
PLATFORMS = [Platform.SENSOR]

CONF_ACCOUNT_ID = "account_id"
CONF_SERVER = "server"

SERVER_OUS = "EU"
SERVER_US = "US"
