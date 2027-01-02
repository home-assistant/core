"""The Flume component."""

from datetime import timedelta
import logging

from aiohttp import ClientError
from pyflumeng import FlumeError

from homeassistant.const import Platform

DOMAIN = "flume"

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
]

DEFAULT_NAME = "Flume Sensor"

# Flume API limits queries to 120 per hour
NOTIFICATION_SCAN_INTERVAL = timedelta(minutes=5)
DEVICE_SCAN_INTERVAL = timedelta(minutes=1)
DEVICE_CONNECTION_SCAN_INTERVAL = timedelta(minutes=60)

LOGGER = logging.getLogger(__package__)

FLUME_ERRORS = (FlumeError, ClientError, OSError)

FLUME_TYPE_BRIDGE = 1
FLUME_TYPE_SENSOR = 2

# Unrecognized battery levels map to unknown.
BATTERY_LEVEL_IS_LOW = {"low": True, "medium": False, "high": False}

CONF_TOKEN_FILE = "token_filename"
BASE_TOKEN_FILENAME = "FLUME_TOKEN_FILE"


NOTIFICATION_HIGH_FLOW = "High Flow Alert"
NOTIFICATION_BRIDGE_DISCONNECT = "Bridge Disconnection"
BRIDGE_NOTIFICATION_KEY = "connected"
BRIDGE_NOTIFICATION_RULE = "Bridge Disconnection"
NOTIFICATION_LEAK_DETECTED = "Flume Smart Leak Alert"
