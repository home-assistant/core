"""Constants for the WAVIoT HOME integration."""

from datetime import timedelta
import logging

DOMAIN = "waviot_home"

LOGGER = logging.getLogger(__package__)

CONF_JWT = "jwt"
CONF_REFRESH_TOKEN = "refresh_token"

UPDATE_INTERVAL = timedelta(minutes=15)
